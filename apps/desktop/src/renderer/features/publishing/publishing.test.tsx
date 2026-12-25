import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import { PublishScreen } from './PublishScreen';
import type { Origin, Plan, Sending } from './requests';

const VERSION = '01900000-0000-7000-8017-000000000001';
const SERVER = '01900000-0000-7000-8017-0000000000a1';
const PROJECT = '01900000-0000-7000-8017-0000000000b1';
const EXPORT = '01900000-0000-7000-8017-0000000000c1';
const SENDING = '01900000-0000-7000-8017-0000000000d1';
const JOB = '01900000-0000-7000-8017-0000000000e1';

const version = { id: VERSION, name: 'v3', line_name: 'Sample line' };

const plan: Plan = {
  export_id: EXPORT,
  version_id: VERSION,
  line_name: 'Sample line',
  number: 3,
  with_rows: true,
  parts: [
    { kind: 'adapter', name: '', files: 2, size_bytes: '2000000' },
    { kind: 'dataset', name: 'Sample claims, version 2', files: 1, size_bytes: '500000' },
  ],
  left_out: [{ what: 'Old claims', reason: 'It was deleted.' }],
  decisions: 2,
  size_bytes: '2500000',
};

const server = (more: Partial<Schemas['TeamServerView']> = {}): Schemas['TeamServerView'] => ({
  id: SERVER,
  name: 'Sample server',
  address: 'https://nx.example.com',
  version: '0.1.0',
  sign_in: 'key',
  is_signed_in: true,
  person: null,
  person_id: null,
  ends_at: null,
  is_managed: false,
  ...more,
});

const sending = (more: Partial<Sending> = {}): Sending => ({
  id: SENDING,
  version_id: VERSION,
  server_id: SERVER,
  server_name: 'Sample server',
  project_there: PROJECT,
  project_name_there: 'Claims',
  line_there: null,
  version_there: null,
  with_rows: true,
  state: 'sending',
  size_bytes: '2500000',
  received_bytes: '1000000',
  job_id: JOB,
  problem: null,
  next_step: null,
  created_at: '2026-12-01T09:00:00Z',
  changed_at: '2026-12-01T09:00:00Z',
  ...more,
});

const origin: Origin = {
  version_id: VERSION,
  line_id: PROJECT,
  line_name_there: 'Sample line',
  number_there: 3,
  published_by: 'Dana Sample',
  published_at: '2026-12-01T09:00:00Z',
  computer: 'sample-laptop',
  has_rows: false,
  notes: ['The key of this computer is not known here.'],
  scores: [
    {
      run_id: 'r1',
      test_set_name: 'Sample tests',
      test_set_version: 1,
      cases: 80,
      passed: 60,
      critical_failures: 1,
      has_blind_cases: false,
      finished_at: '2026-11-30T09:00:00Z',
      slices: [{ name: 'Water', cases: 40, passed: 30 }],
    },
  ],
  decisions: [
    {
      what: 'Release v3',
      is_approved: true,
      reason: 'Good enough for my team.',
      decided_by: 'Dana Sample',
      decided_at: '2026-11-30T10:00:00Z',
    },
  ],
};

type Bridge = NonNullable<Window['nx']>;
type Answers = Record<string, [number, unknown]>;

const START: Answers = {
  [`GET /registry/versions/${VERSION}`]: [200, version],
  'GET /publishing/sendings': [200, []],
  'GET /desktop/team-servers': [200, { items: [server()] }],
  [`GET /publishing/servers/${SERVER}/places`]: [
    200,
    [{ id: PROJECT, name: 'Claims', business_unit: 'Insurance' }],
  ],
  'POST /publishing/plans': [201, plan],
  'POST /publishing/sendings': [201, sending()],
  [`GET /core/jobs/${JOB}`]: [200, { id: JOB, note: 'Sending', stopping: null }],
};

function open(answers: Answers = {}, current: string | null = null) {
  const all = { ...START, ...answers };
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1', '').split('?');
    const [status, body] = all[`${method} ${address}`] ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  const servers = { state: async () => ({ current, servers: [], signIn: null, copyOf: null }) };
  window.nx = { request, servers } as unknown as Bridge;
  render(
    <MemoryRouter>
      <PublishScreen params={{ id: VERSION }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
  const sent = (path: string) =>
    request.mock.calls
      .map(([call]) => call)
      .filter((call) => call.method === 'POST' && call.path === `/api/v1${path}`)
      .map((call) => (call.body ? JSON.parse(call.body) : null));
  return { all, sent };
}

const press = async (name: string | RegExp) =>
  fireEvent.click(await screen.findByRole('button', { name }));

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('lists what would be sent and its size before anything goes to a server', async () => {
  const { sent } = open();
  await screen.findByRole('heading', { name: 'Publish Sample line, v3' });
  await press('List what would be sent');
  await screen.findByRole('heading', { name: 'What would be sent: 2.5 MB' });
  expect(sent('/publishing/plans')).toEqual([{ version_id: VERSION, with_rows: true }]);
  expect(screen.getByText('Training rows: Sample claims, version 2')).toBeTruthy();
  expect(screen.getByText(/Also 2 decisions from this computer/)).toBeTruthy();
  expect(screen.getByText('Old claims')).toBeTruthy();
  expect(sent('/publishing/sendings')).toEqual([]);
});

it('sends the list that the user saw to a project where they may build', async () => {
  const { all, sent } = open();
  await press('List what would be sent');
  // The only server where somebody is signed in is chosen already.
  const projects = await screen.findByLabelText('Project on the server');
  await press('Send 2.5 MB to Sample server');
  await screen.findByText('Choose the project on the server.');
  expect(sent('/publishing/sendings')).toEqual([]);

  fireEvent.change(projects, { target: { value: PROJECT } });
  all['GET /publishing/sendings'] = [200, [sending()]];
  await press('Send 2.5 MB to Sample server');
  await screen.findByRole('heading', { name: 'Uploads of this version' });
  expect(sent('/publishing/sendings')).toEqual([
    {
      export_id: EXPORT,
      server_id: SERVER,
      place: { id: PROJECT, name: 'Claims', business_unit: 'Insurance' },
      key: expect.any(String),
    },
  ]);
  expect(screen.getByRole('progressbar', { name: 'Sending' })).toBeTruthy();
  expect(screen.getByText('1 MB of 2.5 MB')).toBeTruthy();
  // The list is gone, so that nobody sends it a second time by mistake.
  expect(screen.getByRole('button', { name: 'List what would be sent' })).toBeTruthy();
});

it('can keep the rows on this computer', async () => {
  const { sent } = open();
  fireEvent.click(await screen.findByLabelText('Keep them on this computer'));
  await press('List what would be sent');
  await waitFor(() =>
    expect(sent('/publishing/plans')).toEqual([{ version_id: VERSION, with_rows: false }]),
  );
});

it('shows the rule of the server that refuses, and keeps what was chosen', async () => {
  open({
    'POST /publishing/sendings': [
      409,
      {
        code: 'publishing.model_blocked',
        title: 'Refused',
        detail: '“Sample server” does not allow the base model “Sample student”.',
        next_step: 'Train with another base model.',
        status: 409,
      },
    ],
  });
  await press('List what would be sent');
  fireEvent.change(await screen.findByLabelText('Project on the server'), {
    target: { value: PROJECT },
  });
  await press('Send 2.5 MB to Sample server');
  await screen.findByText(/does not allow the base model “Sample student”/);
  expect(screen.getByLabelText<HTMLSelectElement>('Project on the server').value).toBe(PROJECT);
});

it('says what to do without a server, a sign-in or a project', async () => {
  open({ 'GET /desktop/team-servers': [200, { items: [] }] });
  await press('List what would be sent');
  const add = await screen.findByRole('link', { name: 'Add a team server' });
  expect(add.getAttribute('href')).toBe('/desktop/workspaces');
  cleanup();

  open({ 'GET /desktop/team-servers': [200, { items: [server({ is_signed_in: false })] }] });
  await press('List what would be sent');
  await screen.findByRole('link', { name: 'Sign in to a team server' });
  const choice = screen.getByRole<HTMLOptionElement>('option', { name: /Sample server/ });
  expect(choice.disabled).toBe(true);
  cleanup();

  open({ [`GET /publishing/servers/${SERVER}/places`]: [200, []] });
  await press('List what would be sent');
  await screen.findByText('You may not build in any project there');
});

it('lets a stopped upload go on, and says what is not sent again', async () => {
  const stopped = sending({
    state: 'stopped',
    problem: 'The server does not answer.',
    next_step: 'Let it go on when you are connected.',
  });
  const { all, sent } = open({
    'GET /publishing/sendings': [200, [stopped]],
    [`POST /publishing/sendings/${SENDING}/again`]: [200, sending()],
  });
  await screen.findByText(/The server has 1 MB of 2.5 MB already/);
  all['GET /publishing/sendings'] = [200, [sending()]];
  await press('Let it go on');
  await screen.findByRole('progressbar');
  expect(sent(`/publishing/sendings/${SENDING}/again`)).toEqual([null]);
});

it('gives up an upload that is on its way', async () => {
  const { all, sent } = open({
    'GET /publishing/sendings': [200, [sending()]],
    [`POST /core/jobs/${JOB}/cancel`]: [200, {}],
  });
  all['GET /publishing/sendings'] = [200, [sending()]];
  await screen.findByRole('progressbar');
  all['GET /publishing/sendings'] = [200, [sending({ state: 'given_up' })]];
  await press('Give up');
  await screen.findByText('Given up');
  expect(sent(`/core/jobs/${JOB}/cancel`)).toEqual([null]);
});

it('says that a version that arrived is a candidate there', async () => {
  open({ 'GET /publishing/sendings': [200, [sending({ state: 'arrived', with_rows: false })]] });
  await screen.findByText(/It is a candidate there/);
  expect(screen.getByText('Without the training rows')).toBeTruthy();
});

it('shows on the server where a version came from, and that nothing of it is official', async () => {
  open({ [`GET /publishing/origins/${VERSION}`]: [200, { origin }] }, SERVER);
  await screen.findByRole('heading', { name: 'Where Sample line, v3 came from' });
  await screen.findByText('The trail ends on that computer');
  const scores = screen.getByRole('region', {
    name: 'Test results from that computer, not official',
  });
  expect(within(scores).getByText('75% (60 of 80)')).toBeTruthy();
  const decisions = screen.getByRole('region', {
    name: 'Decisions from that computer, not official',
  });
  expect(within(decisions).getByText('Good enough for my team.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'List what would be sent' })).toBeNull();
});

it('says on the server when a version was made there', async () => {
  open({ [`GET /publishing/origins/${VERSION}`]: [200, { origin: null }] }, SERVER);
  await screen.findByText('This version was not published from a desktop app');
});
