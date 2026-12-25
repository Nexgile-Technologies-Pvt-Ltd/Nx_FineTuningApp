import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import { type MyRights, RightsProvider } from '../../app/rights';
import { CopiesScreen } from './CopiesScreen';
import { type Copy, hostOf, stateOfCopy, type Target } from './copies';

// The simulated browser has no dialogs and no layout.
HTMLDialogElement.prototype.showModal = function showModal() {
  this.open = true;
};
HTMLDialogElement.prototype.close = function close() {
  this.open = false;
};
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

// Every name, address and number in this file is made up.
const TARGET: Target = {
  project_id: 'p1',
  tool: 'mlflow',
  address: 'http://tracking.example:5000',
  place: 'Invoices',
  user_name: null,
  has_key: false,
  sends: { settings: true, metrics: true, results: false, links: true },
  is_on: true,
  earlier_runs: false,
  address_allowed: true,
  outside_confirmed_at: null,
  problem: null,
  run_count: 1,
};
const COPY: Copy = {
  run_id: 'r1',
  run_name: 'Run 7',
  line_id: 'l1',
  line_name: 'Invoice answers',
  state: 'succeeded',
  url: 'http://tracking.example:5000/#/experiments/1/runs/abc',
  is_complete: true,
  is_gone: false,
  points: 4200,
  notes: ['The curve “a:b” has the name “a-b” there.'],
  changed_at: '2026-12-01T09:00:00Z',
};

interface Reply {
  status: number;
  value: unknown;
}
type Answer = unknown | ((body: unknown) => unknown);
const refuse = (status: number, code: string, detail: string): Reply => ({
  status,
  value: { type: 'about:blank', title: 'No', status, code, detail, next_step: 'Look at it.' },
});
const isReply = (value: unknown): value is Reply =>
  typeof value === 'object' && value !== null && 'status' in value && 'value' in value;

function playEngine(answers: Record<string, Answer>) {
  const sent: { call: string; body: unknown }[] = [];
  window.nx = {
    request: vi.fn<NxBridge['request']>(async ({ method, path, body }) => {
      const call = `${method} ${path.replace('/api/v1/api/projects/p1', '')}`;
      const data = body ? JSON.parse(body) : null;
      sent.push({ call, body: data });
      const answer = answers[call];
      const value = typeof answer === 'function' ? answer(data) : answer;
      const reply = isReply(value) ? value : { status: 200, value };
      return {
        status: reply.status,
        contentType: reply.status < 400 ? 'application/json' : 'application/problem+json',
        body: JSON.stringify(reply.value),
      };
    }),
  };
  return sent;
}

function show(options: { project?: string | null; mine?: MyRights } = {}) {
  const { project = 'p1', mine = null } = options;
  return render(
    <RightsProvider mine={mine}>
      <MemoryRouter>
        <CopiesScreen params={{}} query={new URLSearchParams()} projectId={project} />
      </MemoryRouter>
    </RightsProvider>,
  );
}

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('asks for a project first', () => {
  playEngine({});
  show({ project: null });
  expect(screen.getByText('No project is open')).toBeDefined();
});

it('sends copies to an MLflow server after the user has allowed the address', async () => {
  let target: Target | null = null;
  const sent = playEngine({
    'GET /run-target': () => target,
    'GET /run-copies': [],
    'PUT /run-target': (body: unknown) => {
      if (!(body as Schemas['TargetWanted']).allow_address) {
        return refuse(409, 'api.address_not_allowed', 'The app may not connect there yet.');
      }
      target = TARGET;
      return target;
    },
    'POST /run-target/try': () => target,
  });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Choose a tool' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText('Enter the address of the server.')).toBeDefined();
  expect(screen.getByText('Enter the name of the experiment.')).toBeDefined();
  expect(sent.filter(({ call }) => call.startsWith('PUT'))).toEqual([]);

  type(/^Address/, 'http://tracking.example:5000');
  type(/^Experiment/, 'Invoices');
  fireEvent.click(screen.getByLabelText('Results'));
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  const question = await screen.findByRole('alertdialog', {
    name: 'Let the app connect to tracking.example:5000?',
  });
  fireEvent.click(within(question).getByRole('button', { name: 'Allow the address' }));

  expect(await screen.findByText('No copy yet')).toBeDefined();
  expect(screen.getByText('Name and state, Settings, Metrics, Links')).toBeDefined();
  // The app says at once whether the tool answers.
  await waitFor(() => expect(sent.map(({ call }) => call)).toContain('POST /run-target/try'));
  expect(sent.filter(({ call }) => call === 'PUT /run-target').at(-1)?.body).toEqual({
    tool: 'mlflow',
    address: 'http://tracking.example:5000',
    place: 'Invoices',
    user_name: null,
    key: null,
    session_only: false,
    sends: { settings: true, metrics: true, results: false, links: true },
    earlier_runs: false,
    allow_address: true,
    outside_confirmed: false,
  });
});

it('asks once more before runs leave the company', async () => {
  const sent = playEngine({
    'GET /run-target': null,
    'GET /run-copies': [],
    'PUT /run-target': (body: unknown) => {
      const wanted = body as Schemas['TargetWanted'];
      if (!wanted.allow_address) return refuse(409, 'api.address_not_allowed', 'Not yet.');
      if (!wanted.outside_confirmed) return refuse(409, 'api.outside_not_confirmed', 'Outside.');
      return { ...TARGET, tool: 'wandb' };
    },
    'POST /run-target/try': TARGET,
  });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Choose a tool' }));
  fireEvent.click(screen.getByLabelText('Weights & Biases'));
  expect((screen.getByLabelText(/^Address/) as HTMLInputElement).value).toBe(
    'https://api.wandb.ai',
  );
  type(/^Project/, 'team/invoices');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText('Weights & Biases needs a key.')).toBeDefined();
  type(/^Key/, 'made-up-key');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Allow the address' }));
  const question = await screen.findByRole('alertdialog', {
    name: 'Do the runs of this project leave your company?',
  });
  expect(within(question).getByText(/api.wandb.ai is outside your network/)).toBeDefined();
  fireEvent.click(within(question).getByRole('button', { name: 'Yes, they may leave' }));
  await waitFor(() => expect(sent.map(({ call }) => call)).toContain('POST /run-target/try'));
  expect(sent.filter(({ call }) => call === 'PUT /run-target').at(-1)?.body).toMatchObject({
    tool: 'wandb',
    key: 'made-up-key',
    allow_address: true,
    outside_confirmed: true,
  });
});

it('offers to keep the key only for now when the computer has no safe place', async () => {
  playEngine({
    'GET /run-target': null,
    'PUT /run-target': refuse(503, 'security.secret_store_unavailable', 'No safe place.'),
  });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Choose a tool' }));
  type(/^Address/, 'http://tracking.example:5000');
  type(/^Experiment/, 'Invoices');
  type(/^Key/, 'made-up-key');
  expect(screen.queryByLabelText('Keep the key only until the app closes')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByLabelText('Keep the key only until the app closes')).toBeDefined();
});

it('says why nothing arrives, what to do, and that training goes on', async () => {
  const sent = playEngine({
    'GET /run-target': {
      ...TARGET,
      problem: {
        trouble: 'key',
        detail: 'MLflow does not take the key.',
        next_step: 'Enter a new key.',
        since: '2026-12-01T09:00:00Z',
        tries: 3,
        next_try_at: '2026-12-01T09:05:00Z',
      },
    },
    'GET /run-copies': [COPY],
    'POST /run-target/try': TARGET,
    'POST /run-target/switch': { ...TARGET, is_on: false },
  });
  show();
  expect(await screen.findByText('MLflow does not take the key.')).toBeDefined();
  expect(screen.getByText('Enter a new key.')).toBeDefined();
  expect(screen.getByText(/Training goes on/)).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Try now' }));
  await waitFor(() => expect(sent.map(({ call }) => call)).toContain('POST /run-target/try'));
  fireEvent.click(await screen.findByRole('button', { name: 'Stop for now' }));
  await waitFor(() =>
    expect(sent).toContainEqual({ call: 'POST /run-target/switch', body: { on: false } }),
  );
});

it('lists the runs with a link, and says what is different there', async () => {
  playEngine({ 'GET /run-target': TARGET, 'GET /run-copies': [COPY] });
  show();
  const link = await screen.findByRole('link', { name: 'Open the copy of “Run 7” in MLflow' });
  expect(link.getAttribute('href')).toBe(COPY.url);
  expect(screen.getByRole('link', { name: 'Run 7' }).getAttribute('href')).toBe(
    '/training/runs/r1',
  );
  fireEvent.click(screen.getByRole('button', { name: 'What is different in the copy of “Run 7”' }));
  expect(screen.getByText('The curve “a:b” has the name “a-b” there.')).toBeDefined();
});

it('asks before it forgets the address and the key', async () => {
  const sent = playEngine({
    'GET /run-target': TARGET,
    'GET /run-copies': [],
    'DELETE /run-target': { status: 204, value: null },
  });
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Remove' }));
  const question = screen.getByRole('alertdialog', { name: 'Send no more copies to MLflow?' });
  expect(sent.map(({ call }) => call)).not.toContain('DELETE /run-target');
  fireEvent.click(within(question).getByRole('button', { name: 'Remove' }));
  await waitFor(() => expect(sent.map(({ call }) => call)).toContain('DELETE /run-target'));
});

it('shows people without the right what is sent, but no buttons', async () => {
  playEngine({ 'GET /run-target': TARGET, 'GET /run-copies': [COPY] });
  const mine: MyRights = {
    everywhere: [],
    projects: [{ project_id: 'p1', rights: ['look'] }],
  };
  show({ mine });
  expect(await screen.findByText('Name and state, Settings, Metrics, Links')).toBeDefined();
  for (const name of ['Try now', 'Change', 'Remove', 'Stop for now']) {
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
});

it('shows an error with a way to try again', async () => {
  playEngine({ 'GET /run-target': refuse(500, 'internal', 'Something broke.') });
  show();
  expect(await screen.findByText('Something broke.')).toBeDefined();
  expect(screen.getByRole('button', { name: /try again/i })).toBeDefined();
});

it('names the state of a copy', () => {
  expect(stateOfCopy(COPY).words).toBe('Complete');
  expect(stateOfCopy({ ...COPY, state: 'running' }).words).toBe('Up to the last checkpoint');
  expect(stateOfCopy({ ...COPY, is_complete: false }).words).toBe('On its way');
  expect(stateOfCopy({ ...COPY, is_gone: true }).words).toBe('Deleted there');
  expect(hostOf('tracking.example/x')).toBe('tracking.example');
  expect(hostOf('://')).toBe('://');
});
