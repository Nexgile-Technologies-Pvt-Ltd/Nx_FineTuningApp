import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { LogScreen } from './LogScreen';
import { type LogDetails, type LogEntry, type LogState, startOf } from './log';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

// Every name, number and price in this file is made up.
const entry: LogEntry = {
  id: '01900000-0000-7000-9200-000000000001',
  at: '2026-12-25T09:00:00Z',
  project_id: 'p1',
  agent_id: 'a1',
  agent_name: 'Sample: Claims agent',
  task: null,
  unknown_task: true,
  target_id: 't1',
  target_name: 'Sample: Frontier model',
  kind: 'frontier',
  result: 'failed',
  error_code: 'router.model_unreachable',
  reason: '“Sample: Frontier model” is the usual model of this agent.',
  policy_number: 3,
  input_tokens: 1200,
  cached_input_tokens: 200,
  output_tokens: 40,
  usage_estimated: false,
  cost: null,
  first_token_ms: null,
  total_ms: 812.4,
  added_ms: 2.1,
  streamed: false,
  is_test: false,
};
const details: LogDetails = {
  entry,
  policy_version_id: 'v3',
  rule_names: ['Claims go to our own model'],
  limit_names: [],
  price_id: null,
  details: { data_class: 'personal', region: null, has_tools: true, request_tokens: 1300 },
  unknown_details: ['region'],
  user_digest: null,
  conversation_digest: null,
  conversation: null,
  hard_case: null,
  confidence: null,
  candidates: [
    {
      target_id: 't1',
      name: 'Sample: Frontier model',
      kind: 'frontier',
      verdict: 'chosen',
      reason_code: 'router.usual_model',
      reason: 'It is the usual model of this agent.',
      evaluation_id: null,
      estimated_cost: null,
    },
    {
      target_id: 't2',
      name: 'Sample: Claims triage v2',
      kind: 'tuned',
      verdict: 'refused',
      reason_code: 'router.not_passed',
      reason: 'This model has not passed the tests for “Claims triage”.',
      evaluation_id: null,
      estimated_cost: null,
    },
  ],
};
const state: LogState = {
  days: 90,
  oldest_at: '2026-12-01T00:00:00Z',
  summarised_until: null,
  gaps: [],
  waiting_entries: 0,
  problem: null,
  without_cost: 0,
  ledger_problem: null,
};

type Answer = [status: number, body: unknown];

function open(answers: Record<string, () => Answer> = {}, query = 'project=p1') {
  const all: Record<string, () => Answer> = {
    'GET /log/state': () => [200, state],
    'GET /log': () => [200, { items: [entry], next_cursor: null }],
    [`GET /log/entries/${entry.id}`]: () => [200, details],
    'GET /agents': () => [200, []],
    'GET /targets': () => [200, []],
    ...answers,
  };
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const plain = path.split('?')[0]?.replace('/api/v1/router', '');
    const [status, value] = all[`${method} ${plain}`]?.() ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  render(
    <MemoryRouter>
      <LogScreen params={{}} query={new URLSearchParams(query)} />
    </MemoryRouter>,
  );
  return (method: string, path: string) =>
    request.mock.calls
      .map(([call]) => call)
      .filter((call) => call.method === method && call.path.split('?')[0]?.endsWith(path));
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('shows why this model was chosen and why the others were not', async () => {
  open();
  fireEvent.click(await screen.findByText('Sample: Claims agent'));
  const panel = within(await screen.findByRole('dialog', { name: 'One decision' }));
  expect(
    await panel.findByText(/usual model of this agent\.$/, { selector: 'td, div' }),
  ).toBeTruthy();
  expect(panel.getByText(/has not passed the tests/)).toBeTruthy();
  expect(panel.getByText('The gateway could not reach the model.')).toBeTruthy();
  expect(panel.getByText('Version 3')).toBeTruthy();
  expect(panel.getByText('The policy does not know this task')).toBeTruthy();
  expect(panel.getByText(/A word that the policy does not know/)).toBeTruthy();
  // An unknown cost is never shown as zero.
  expect(panel.getByText(/^Not known\. The price/)).toBeTruthy();
});

it('opens the entry that the address names, for a cost that leads to its request', async () => {
  const sent = open({}, `entry=${entry.id}`);
  const panel = within(await screen.findByRole('dialog', { name: 'One decision' }));
  expect(await panel.findByText(/has not passed the tests/)).toBeTruthy();
  expect(sent('GET', `/log/entries/${entry.id}`)).toHaveLength(1);
  fireEvent.click(panel.getByRole('button', { name: /close/i }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(screen.getByText('Sample: Claims agent')).toBeTruthy();
});

it('shows which sign made a stronger model answer', async () => {
  const hard: LogDetails = {
    ...details,
    confidence: 0.41,
    conversation: {
      known_by: 'text',
      state: 'changed',
      from_target_id: 't2',
      from_target_name: 'Sample: Claims triage v2',
      reason_code: 'router.low_confidence',
      reason: 'Another model was too unsure of its answer.',
    },
    hard_case: {
      rule_id: 'h1',
      to_target_id: 't1',
      to_target_name: 'Sample: Frontier model',
      outcome: 'passed_up',
      signal: 'low_confidence',
      what: 'unsure',
      value: 0.41,
      limit: 0.6,
      reason_code: '',
      reason: '',
      first: {
        target_id: 't2',
        target_name: 'Sample: Claims triage v2',
        input_tokens: 1200,
        cached_input_tokens: null,
        output_tokens: 31,
        total_ms: 90,
        cost: { amount_micros: '4200', currency: 'USD' },
      },
    },
  };
  open({ [`GET /log/entries/${entry.id}`]: () => [200, hard] });
  fireEvent.click(await screen.findByText('Sample: Claims agent'));
  const panel = within(await screen.findByRole('dialog', { name: 'One decision' }));
  expect(await panel.findByText('A stronger model answered')).toBeTruthy();
  expect(panel.getByText(/was 41% sure of its answer.*at least 60%/)).toBeTruthy();
  expect(
    panel.getByText(/triage v2, 1,200 tokens in and 31 out. It cost .*0\.0042 more/),
  ).toBeTruthy();
  expect(panel.getByText(/It had “Sample: Claims triage v2” before\. Another model/)).toBeTruthy();
});

it('asks the engine for each filter', async () => {
  const sent = open();
  await screen.findByText('Sample: Claims agent');
  fireEvent.change(screen.getByLabelText('Result'), { target: { value: 'failed' } });
  fireEvent.change(screen.getByLabelText('Task'), { target: { value: '?unknown' } });
  fireEvent.change(screen.getByLabelText('Period'), { target: { value: '' } });
  await waitFor(() => {
    const last = new URLSearchParams(sent('GET', '/log').at(-1)?.path.split('?')[1]);
    expect(last.get('result')).toBe('failed');
    expect(last.get('unknown_task')).toBe('true');
    expect(last.get('project_id')).toBe('p1');
    expect(last.has('since')).toBe(false);
  });
});

it('never puts the ID of a person into an address', async () => {
  const sent = open({
    'POST /log/digests': () => [200, { user_digest: 'abc', conversation_digest: 'def' }],
  });
  await screen.findByText('Sample: Claims agent');
  fireEvent.change(screen.getByLabelText('What to look for'), { target: { value: 'person' } });
  fireEvent.change(screen.getByLabelText('ID of the person'), {
    target: { value: 'person@example.org' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Look for it' }));
  expect(await screen.findByText('Only the requests of one person are shown')).toBeTruthy();
  await waitFor(() => expect(sent('GET', '/log').at(-1)?.path).toContain('user_digest=abc'));
  expect(sent('GET', '/log').every((call) => !call.path.includes('example.org'))).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'Show all again' }));
  await waitFor(() => expect(sent('GET', '/log').at(-1)?.path).not.toContain('user_digest'));
});

it('tells where entries are missing and that the log is at risk', async () => {
  open({
    'GET /log/state': () => [
      200,
      {
        ...state,
        problem: 'The decision log cannot be stored in the workspace.',
        waiting_entries: 12,
        without_cost: 7,
        ledger_problem: 'Sample: the ledger cannot be read.',
        gaps: [
          { since: null, until: '2026-12-25T09:00:00Z', lost: 3, reason: 'router.log_full' },
          {
            since: '2026-12-24T09:00:00Z',
            until: '2026-12-24T09:01:00Z',
            lost: null,
            reason: 'router.gateway_stopped',
          },
        ],
      } satisfies LogState,
    ],
    'GET /log': () => [200, { items: [], next_cursor: null }],
  });
  expect(await screen.findByText(/cannot be stored in the workspace/)).toBeTruthy();
  expect(screen.getByText(/12 entries wait/)).toBeTruthy();
  expect(screen.getByText(/^3 entries before/)).toBeTruthy();
  expect(screen.getByText(/the ledger cannot be read\. 7 requests wait/)).toBeTruthy();
  expect(screen.getByText(/ended without a warning/)).toBeTruthy();
  expect(await screen.findByText('No request fits')).toBeTruthy();
});

it('warns before older decisions go', async () => {
  const sent = open({ 'PUT /log/time': () => [200, { ...state, days: 30 }] });
  fireEvent.click(await screen.findByRole('button', { name: 'Change the time' }));
  const dialog = within(await screen.findByRole('dialog', { name: /How long/ }));
  expect(dialog.queryByText(/cannot be undone/)).toBeNull();
  fireEvent.change(dialog.getByLabelText('How long'), { target: { value: '3' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }));
  expect(await dialog.findByText(/Enter a number from 7/)).toBeTruthy();
  fireEvent.change(dialog.getByLabelText('How long'), { target: { value: '30' } });
  expect(dialog.getByText(/cannot be undone/)).toBeTruthy();
  fireEvent.click(dialog.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(sent('PUT', '/log/time')[0]?.body).toBe('{"days":30}'));
});

it('shows a problem with a way on', async () => {
  open({
    'GET /log': () => [
      500,
      { code: 'sample.code', detail: 'Sample: it did not work.', next_step: 'Try again.' },
    ],
  });
  expect(await screen.findByText('Sample: it did not work.')).toBeTruthy();
});

it('knows when a period starts', () => {
  const now = new Date('2026-12-25T10:00:00Z');
  expect(startOf('1', now)).toBe('2026-12-24T10:00:00.000Z');
  expect(startOf('', now)).toBeNull();
});
