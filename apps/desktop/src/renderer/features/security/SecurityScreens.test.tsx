import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { ActivityScreen } from './ActivityScreen';
import { ConnectionsScreen } from './ConnectionsScreen';
import { COMMAND, ConsoleScreen } from './ConsoleScreen';
import { SecretsScreen } from './SecretsScreen';
import { SignInScreen } from './SignInScreen';
import { actionWords, addressWords } from './words';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

/** What the user of the desktop app may do. */
const everything = { everywhere: ['look', 'manage'], projects: [], people_sign_in: false };

type Answer = [status: number, body: unknown];

/** Play the engine. The key is the method and the path without the query. */
function playEngine(answers: Record<string, (body: string | null) => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const plain = path.split('?')[0]?.replace('/api/v1/security', '');
    const known: typeof answers = { 'GET /my-rights': () => [200, everything], ...answers };
    const [status, value] = known[`${method} ${plain}`]?.(body) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

function open(screenUnderTest: ReactElement) {
  render(<MemoryRouter>{screenUnderTest}</MemoryRouter>);
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const nothing: Answer = [200, { items: [], next_cursor: null }];

// Every name and number in this file is made up.
const damaged = {
  intact: false,
  checked: 41,
  last_entry: { number: 41, digest: 'a'.repeat(64) },
  first_damaged: 42,
  reason: 'It was changed.',
};

it('says what an intact log proves, and what it does not', async () => {
  const intact = { ...damaged, intact: true, first_damaged: null, reason: null };
  playEngine({ 'GET /activity': () => nothing, 'GET /activity/check': () => [200, intact] });
  open(<ActivityScreen />);
  await screen.findByText('Nothing has happened yet');
  fireEvent.click(screen.getByRole('button', { name: 'Check the log' }));
  await screen.findByText('All 41 entries are intact.');
  screen.getByText(/owner of this computer could do that/);
  screen.getByText('a'.repeat(64));
});

it('names the first damaged entry', async () => {
  playEngine({ 'GET /activity': () => nothing, 'GET /activity/check': () => [200, damaged] });
  open(<ActivityScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Check the log' }));
  await screen.findByText('The log was changed outside the app, at entry 42.');
});

it('shows why the log cannot be read', async () => {
  const problem = {
    type: 'about:blank',
    title: 'x',
    status: 503,
    code: 'security.audit_unavailable',
    detail: 'The log cannot be read.',
    next_step: 'Free some disk space.',
  };
  playEngine({ 'GET /activity': () => [503, problem] });
  open(<ActivityScreen />);
  await screen.findByText(/The log cannot be read\./);
  screen.getByText(/Free some disk space\./);
});

const settings = { offline: false, proxy: 'system', certificate_file: null };
const address = {
  id: '0193f000-0000-7000-8000-000000000000',
  purpose: 'source_sync',
  host: 'sample.sharepoint.com',
  port: 443,
  internal: false,
  note: 'Sample claims',
  added_at: '2026-12-25T09:00:00Z',
  managed: false,
};

it('allows an address, and takes it back after a question', async () => {
  let allowed: unknown[] = [];
  const request = playEngine({
    'GET /allowed-addresses': () => [200, allowed],
    'GET /destinations': () => [200, []],
    'GET /connections': () => nothing,
    'GET /network-settings': () => [200, settings],
    'POST /allowed-addresses': () => {
      allowed = [address];
      return [201, address];
    },
    [`DELETE /allowed-addresses/${address.id}`]: () => {
      allowed = [];
      return [204, null];
    },
  });
  open(<ConnectionsScreen />);
  await screen.findByText('No address is allowed');
  fireEvent.click(screen.getByRole('button', { name: 'Allow an address' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('button', { name: 'Allow the address' }));
  await dialog.findByText('Enter the name of the server.');
  dialog.getByText('Choose what the app may do there.');
  expect(request.mock.calls.some(([sent]) => sent.method === 'POST')).toBe(false);

  fireEvent.change(dialog.getByLabelText('Address'), { target: { value: address.host } });
  fireEvent.change(dialog.getByLabelText('Purpose'), { target: { value: 'source_sync' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Allow the address' }));
  await screen.findByText('sample.sharepoint.com');
  const post = request.mock.calls.find(([sent]) => sent.method === 'POST')?.[0];
  expect(JSON.parse(post?.body ?? '')).toMatchObject({ purpose: 'source_sync', internal: false });

  fireEvent.click(screen.getByRole('button', { name: 'Take back' }));
  fireEvent.click(screen.getByRole('button', { name: 'Take back the permission' }));
  await screen.findByText('No address is allowed');
});

it('leaves out what somebody may not do on the team server', async () => {
  const project = 'a7d1';
  const viewer = { everywhere: [], projects: [{ project_id: project, rights: ['look'] }] };
  playEngine({ 'GET /activity': () => nothing, 'GET /my-rights': () => [200, viewer] });
  open(<ActivityScreen />);
  await screen.findByText('Nothing has happened yet');
  screen.getByRole('button', { name: 'Export as proof' });
  expect(screen.queryByRole('button', { name: 'Check the log' })).toBeNull();
  expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual(['Activity log']);
  cleanup();

  playEngine({
    'GET /my-rights': () => [200, { everywhere: ['look'], projects: [] }],
    'GET /allowed-addresses': () => [200, [address]],
    'GET /destinations': () => [200, []],
    'GET /connections': () => nothing,
  });
  open(<ConnectionsScreen />);
  await screen.findByRole('tab', { name: 'Activity log' });
  await screen.findByText(address.host, { exact: false });
  expect(screen.queryByRole('button', { name: 'Take back' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Allow an address' })).toBeNull();
  expect(screen.queryByText('Your network')).toBeNull();
  expect(screen.queryByRole('tab', { name: 'Passwords and keys' })).toBeNull();
});

it('changes only the setting of the network that was changed', async () => {
  const request = playEngine({
    'GET /allowed-addresses': () => [200, []],
    'GET /destinations': () => [200, []],
    'GET /connections': () => nothing,
    'GET /network-settings': () => [200, settings],
    'PATCH /network-settings': () => [200, { ...settings, offline: true }],
  });
  open(<ConnectionsScreen />);
  fireEvent.click(await screen.findByLabelText('Work offline'));
  fireEvent.click(screen.getByRole('button', { name: 'Save the settings' }));
  await waitFor(() => {
    const patch = request.mock.calls.find(([sent]) => sent.method === 'PATCH')?.[0];
    expect(patch?.body).toBe(JSON.stringify({ offline: true }));
  });
  await screen.findByText('The settings were saved.');
});

const secret = {
  name: 'sources/sample/client_secret',
  label: 'Client secret of “Sample claims”',
  state: 'needs_entry',
  updated_at: '2026-12-25T09:00:00Z',
  screen_path: '/sources',
};
const noStore = {
  state: 'unavailable',
  name: 'No secret store',
  reason: 'The keyring has no password.',
  next_step: 'Set one, then try again.',
};

it('never chooses "for this session only" for the user', async () => {
  const request = playEngine({
    'GET /secrets': () => [200, { store: noStore, secrets: [secret] }],
    'PUT /secrets': () => [200, { ...secret, state: 'session_only' }],
  });
  open(<SecretsScreen />);
  await screen.findByText('There is no safe place to save passwords and keys.');
  screen.getByText(/The keyring has no password\. Set one, then try again\./);
  screen.getByText('1 password or key is not on this computer.');
  fireEvent.click(screen.getByRole('button', { name: 'Enter again' }));
  const dialog = within(screen.getByRole('dialog'));
  const field = dialog.getByLabelText('New password or key');
  expect(field.getAttribute('type')).toBe('password');
  fireEvent.change(field, { target: { value: 'sample value' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Save the new value' }));
  await dialog.findByText('Choose where to keep it.');
  fireEvent.click(dialog.getByLabelText('For this session only'));
  fireEvent.click(dialog.getByRole('button', { name: 'Save the new value' }));
  await waitFor(() => {
    const put = request.mock.calls.find(([sent]) => sent.method === 'PUT')?.[0];
    expect(JSON.parse(put?.body ?? '')).toEqual({
      name: secret.name,
      value: 'sample value',
      session_only: true,
    });
  });
});

it('asks to unlock the store, and shows the secrets after that', async () => {
  let state = 'locked';
  const store = () => ({ state, name: 'Sample keyring', reason: null, next_step: null });
  playEngine({
    'GET /secrets': () => [200, { store: store(), secrets: [] }],
    'POST /secrets/unlock': () => {
      state = 'ready';
      return [200, store()];
    },
  });
  open(<SecretsScreen />);
  await screen.findByText('Sample keyring is locked.');
  fireEvent.click(screen.getByRole('button', { name: 'Unlock the store' }));
  await screen.findByText('Sample keyring is ready.');
});

it('puts codes into words', () => {
  expect(actionWords('datasets.version_frozen')).toBe('Version frozen');
  expect(addressWords({ host: 'gpu1', port: 22 })).toBe('gpu1:22');
  expect(addressWords({ host: '', port: 0 })).toBe('Not readable');
});

// -- the console ------------------------------------------------------------------------------ //

const at = (seconds: number) => new Date(Date.UTC(2026, 11, 25, 12, 0, -seconds)).toISOString();

const part = (id: string, title: string, state: string, more: object = {}) => ({
  id,
  title,
  state,
  says: `${title} says so.`,
  next_step: null,
  answered_at: at(12),
  last_problem: null,
  ...more,
});

const health = {
  now: at(0),
  ask_every_seconds: 30,
  version: '0.1.0',
  is_server: true,
  people_sign_in: true,
  started_at: at(4000),
  parts: [
    part('database', 'Database', 'works'),
    part('gateway', 'Gateway for agents', 'no_answer', {
      next_step: 'Wait a minute.',
      answered_at: at(840),
      last_problem: { at: at(5), says: 'No answer in 10 seconds.', next_step: null },
    }),
    part('modules', 'Modules', 'care'),
  ],
  capacity: {
    measured_at: at(20),
    gpus: [
      {
        name: 'Made-up GPU',
        total_bytes: String(24 * 1024 ** 3),
        used_bytes: String(6 * 1024 ** 3),
        free_bytes: String(18 * 1024 ** 3),
      },
    ],
    runs_at_work: 1,
    runs_waiting: 3,
    model_servers: null,
  },
  backups: {
    count: 0,
    last_at: null,
    last_size_bytes: null,
    tested_at: null,
    test_was_good: null,
    says: 'The app does not know of a backup of this server.',
    next_step: 'Back up the database.',
  },
  running: [],
  latest: [{ at: at(60), by: 'Ada', action: 'security.console_log_check', result: 'started' }],
};

it('shows how each part is, and how old each value is', async () => {
  playEngine({ 'GET /console': () => [200, health] });
  open(<ConsoleScreen />);
  await screen.findByText('1 part does not work, and 1 needs a look.');
  const [, database, gateway] = within(screen.getByRole('grid', { name: 'Parts of the app' }))
    .getAllByRole('row')
    .map((row) => row.textContent);
  expect(database).toContain('Works');
  expect(database).toContain('12 s ago');
  expect(gateway).toContain('No answer');
  expect(gateway).toContain('Wait a minute.');
  expect(gateway).toContain('Old: 14 min ago');
  const gpu = within(screen.getByRole('grid', { name: 'GPU memory' })).getAllByRole('row')[1];
  expect(gpu?.textContent).toBe('Made-up GPU24 GB6 GB18 GB');
  screen.getByText('Training runs that wait');
  screen.getByText('Not known');
  screen.getByText(COMMAND);
});

it('says who started an action that runs, and does not start a second one', async () => {
  const running = [{ action: 'check_log', job_id: '1', started_at: at(60), started_by: 'Ada' }];
  playEngine({ 'GET /console': () => [200, { ...health, running }] });
  open(<ConsoleScreen />);
  await screen.findByText(/“Check the whole activity log” is running. Ada started it at/);
  const button = screen.getByRole('button', { name: 'Check the whole activity log' });
  expect(button.getAttribute('aria-disabled')).toBe('true');
});

it('asks before everybody is signed out', async () => {
  const request = playEngine({
    'GET /console': () => [200, health],
    'POST /console/sign-everybody-out': () => [200, { count: 4 }],
  });
  open(<ConsoleScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Sign everybody out' }));
  const dialog = await screen.findByRole('alertdialog');
  expect(request.mock.calls.some(([one]) => one.method === 'POST')).toBe(false);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Sign everybody out' }));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  expect(request.mock.calls.some(([one]) => one.method === 'POST')).toBe(true);
});

it('names the command when the console does not answer', async () => {
  const problem = { title: 'Down', status: 503, code: 'x', detail: 'Down.', next_step: 'Wait.' };
  playEngine({ 'GET /console': () => [503, problem] });
  open(<ConsoleScreen />);
  await screen.findByText(COMMAND);
});

// -- the login --------------------------------------------------------------------------------- //

const onServer: Answer = [200, { ...everything, people_sign_in: true }];
const empty = {
  address: null,
  answer_addresses: [],
  limits: { longest_minutes: 480, idle_minutes: 60 },
  setup_is_open: true,
  providers: [],
  role_rules: [],
};
const PROVIDER = '01900000-0000-7000-8000-00000000000a';
const provider = {
  id: PROVIDER,
  kind: 'saml',
  name: 'Made-up AD FS',
  address: 'https://login.example.com/adfs',
  client_id: null,
  groups_from: 'groups',
  certificates: [{ fingerprint: 'ab:cd', ends_at: at(-86_400) }],
  ends_soon_at: at(-86_400),
};
const ready = {
  ...empty,
  address: 'https://nx.example.com',
  answer_addresses: ['https://nx.example.com/oidc', 'https://nx.example.com/saml'],
  providers: [provider],
};

it('leads through the first setup, one step after the other', async () => {
  const request = playEngine({
    'GET /my-rights': () => onServer,
    'GET /identity': () => [200, empty],
    'PUT /identity/address': () => [200, { address: 'https://nx.example.com' }],
  });
  open(<SignInScreen />);
  await screen.findByText(/nobody has signed in as an admin yet/);
  expect(screen.getAllByText('To do')).toHaveLength(4);
  const add = screen.getByRole('button', { name: 'Add with OIDC' });
  expect(add.getAttribute('aria-disabled')).toBe('true');

  const address = screen.getByLabelText('Address');
  fireEvent.change(address, { target: { value: 'http://nx.example.com' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the address' }));
  await screen.findByText(/Enter an address such as https/);
  fireEvent.change(address, { target: { value: 'https://nx.example.com' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the address' }));
  await waitFor(() => expect(request.mock.calls.some(([one]) => one.method === 'PUT')).toBe(true));
});

it('gives a role to a group, for all projects unless somebody chooses one', async () => {
  const sent: unknown[] = [];
  playEngine({
    'GET /my-rights': () => onServer,
    'GET /identity': () => [200, ready],
    'POST /identity/role-rules': (body) => {
      sent.push(JSON.parse(body ?? ''));
      return [201, { ...JSON.parse(body ?? ''), id: PROVIDER }];
    },
  });
  open(<SignInScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Give a role to a group' }));
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.change(dialog.getByLabelText('Group'), { target: { value: ' nx-admins ' } });
  fireEvent.change(dialog.getByLabelText('Role'), { target: { value: 'admin' } });
  dialog.getByText(/Does not read documents or training data/);
  fireEvent.click(dialog.getByRole('button', { name: 'Give the role' }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]).toEqual({
    provider_id: PROVIDER,
    group: 'nx-admins',
    role: 'admin',
    project_id: null,
  });
});

it('warns before a certificate ends, and never removes the only one', async () => {
  playEngine({ 'GET /my-rights': () => onServer, 'GET /identity': () => [200, ready] });
  open(<SignInScreen />);
  await screen.findByText(/The login stops on .*Add the next one/);
  fireEvent.click(screen.getByRole('button', { name: 'Certificates' }));
  const dialog = within(await screen.findByRole('dialog'));
  const remove = dialog.getByRole('button', { name: 'Remove' });
  expect(remove.getAttribute('aria-disabled')).toBe('true');
});

it('shows the sign-in only where people sign in', async () => {
  playEngine({ 'GET /console': () => [200, health] });
  open(<ConsoleScreen />);
  await screen.findByRole('tab', { name: 'Passwords and keys' });
  expect(screen.queryByRole('tab', { name: 'Sign-in' })).toBeNull();
  cleanup();
  playEngine({ 'GET /my-rights': () => onServer, 'GET /console': () => [200, health] });
  open(<ConsoleScreen />);
  await screen.findByRole('tab', { name: 'Sign-in' });
});
