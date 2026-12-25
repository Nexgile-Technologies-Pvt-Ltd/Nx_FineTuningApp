import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { ComputeScreen } from './ComputeScreen';
import { GpuServerScreen } from './GpuServerScreen';
import { type GpuServer, gpusOf, type ServerFile } from './words';

// jsdom has no dialogs.
beforeAll(() => {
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

const GIB = 1024 ** 3;
const KEY = 'SHA256:made-up-fingerprint';

function gpu(id: string) {
  return {
    id,
    vendor: 'nvidia' as const,
    name: 'Sample GPU',
    memory_total_bytes: 80 * GIB,
    memory_free_bytes: 78 * GIB,
    shares_system_memory: false,
    driver_version: '999.99',
    compute_capability: '8.9',
    can_train: true,
    can_serve: true,
    problem: null,
    next_step: null,
  };
}

const check: NonNullable<GpuServer['check']> = {
  machine: {
    os: 'linux',
    os_version: 'Sample Linux 24',
    architecture: 'x86_64',
    processor: 'Sample Processor',
    cores: 32,
    memory_total_bytes: 256 * GIB,
    memory_free_bytes: 200 * GIB,
    disk_total_bytes: 2e12,
    disk_free_bytes: 1e12,
    is_virtual: false,
    is_remote_session: false,
    gpus: [gpu('GPU-a'), gpu('GPU-b')],
  },
  container_program: 'Docker 29',
  can_use_containers: true,
  containers_with_gpu: true,
  notes: [],
  packs: [],
};

function server(values: Partial<GpuServer> = {}): GpuServer {
  return {
    id: 'server-1',
    name: 'Sample server',
    host: 'gpu.example.com',
    port: 22,
    user: 'trainer',
    key_path: '/keys/sample',
    has_password: false,
    jump_host: null,
    jump_port: null,
    jump_user: null,
    folder: '~/.nx-finetuning',
    removes_runs: true,
    gpu_id: null,
    state: 'ready',
    key_to_confirm: null,
    known_key: KEY,
    problem: null,
    next_step: null,
    checked_at: '2026-12-25T09:00:00Z',
    check,
    installing: null,
    install_problem: null,
    install_next_step: null,
    software_offered: '2026.12.2',
    software_hosts: ['files.example.com', 'packs.example.com'],
    download_bytes: 3.3e9,
    runs: [],
    ...values,
  };
}

type Answer = [status: number, body: unknown];

/** Play the engine: answer each request with what `answers` returns for its method and path. */
function playEngine(answers: Record<string, (body: unknown) => Answer>, more: object = {}) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const answer = answers[`${method} ${path.replace('/api/v1/compute/servers', '')}`];
    const [status, result] = answer?.(body ? JSON.parse(body) : null) ?? [404, {}];
    return {
      status,
      contentType: 'application/json',
      body: status === 204 ? '' : JSON.stringify(result),
    };
  });
  window.nx = { request, ...more } as unknown as NonNullable<typeof window.nx>;
  return {
    asked: (method: string, path = '') =>
      request.mock.calls
        .map(([call]) => call)
        .filter((call) => call.method === method && call.path.includes(`/servers${path}`))
        .map((call) => (call.body ? JSON.parse(call.body) : call.path)),
  };
}

const openList = () =>
  render(
    <MemoryRouter>
      <ComputeScreen query={new URLSearchParams('tab=servers')} />
    </MemoryRouter>,
  );
const openServer = (query = '') =>
  render(
    <MemoryRouter>
      <GpuServerScreen params={{ serverId: 'server-1' }} query={new URLSearchParams(query)} />
    </MemoryRouter>,
  );
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));

it('says what a GPU server is good for when there is none', async () => {
  playEngine({ 'GET ': () => [200, { items: [] }] });
  openList();
  await screen.findByText('No GPU servers yet');
  expect(screen.getByText(/You need its address, a user name and an SSH key/)).toBeTruthy();
});

it('lists the servers with their state in words', async () => {
  playEngine({
    'GET ': () => [
      200,
      {
        items: [
          server(),
          server({ id: '2', name: 'Other', state: 'unreachable', problem: 'No answer.' }),
        ],
      },
    ],
  });
  openList();
  await screen.findByText('Ready');
  expect(screen.getByText('Not reached')).toBeTruthy();
  expect(screen.getByText('No answer.')).toBeTruthy();
  expect(screen.getAllByText('2 × Sample GPU, 80 GB')).toHaveLength(2);
});

it('names every missing field, and keeps what was typed when the engine refuses', async () => {
  const engine = playEngine({
    'GET ': () => [200, { items: [] }],
    'POST ': () => [
      400,
      {
        title: 'x',
        status: 400,
        code: 'compute.server',
        detail: 'The key file cannot be found.',
        next_step: 'Choose another file.',
      },
    ],
  });
  openList();
  await screen.findByText('No GPU servers yet');
  press('Add a GPU server');
  press('Save and check');
  await screen.findByText('Enter the user name on the server.');
  expect(screen.getByText('Choose the file with your private key.')).toBeTruthy();
  expect(engine.asked('POST')).toHaveLength(0);

  type('Name', 'Sample server');
  type('Address', 'gpu.example.com');
  type('User name', 'trainer');
  type('Private key', '~/.ssh/id_ed25519');
  type('Port', '70000');
  press('Save and check');
  await screen.findByText('Enter a number from 1 to 65535. The usual one is 22.');
  type('Port', '2222');
  press('Save and check');
  await screen.findByText('The key file cannot be found.');
  expect((screen.getByLabelText('Private key') as HTMLInputElement).value).toBe(
    '~/.ssh/id_ed25519',
  );
  expect(engine.asked('POST')).toEqual([
    {
      name: 'Sample server',
      host: 'gpu.example.com',
      port: 2222,
      user: 'trainer',
      key_path: '~/.ssh/id_ed25519',
      key_password: null,
      session_only: false,
      jump_host: null,
      jump_port: null,
      jump_user: null,
      folder: '~/.nx-finetuning',
      removes_runs: true,
    },
  ]);
});

it('sends a chosen key file as a handle, and the jump host and password with it', async () => {
  const release = vi.fn(async () => undefined);
  const choose = vi.fn(async () => [{ id: 'handle-1', name: 'id_sample', kind: 'file' }]);
  const engine = playEngine(
    { 'GET ': () => [200, { items: [] }], 'POST ': () => [201, server()] },
    { files: { choose, release } },
  );
  openList();
  await screen.findByText('No GPU servers yet');
  press('Add a GPU server');
  type('Name', 'Sample server');
  type('Address', 'gpu.example.com');
  type('User name', 'trainer');
  press('Choose the key file');
  await waitFor(() =>
    expect((screen.getByLabelText('Private key') as HTMLInputElement).value).toBe('id_sample'),
  );
  type('Password of the key (optional)', 'made-up words');
  fireEvent.click(screen.getByLabelText('Keep the password only until the app closes'));
  fireEvent.click(screen.getByLabelText('Go through a jump host'));
  type('Address of the jump host', 'jump.example.com');
  press('Save and check');
  await waitFor(() => expect(release).toHaveBeenCalledWith(['handle-1']));
  expect(engine.asked('POST')[0]).toMatchObject({
    key_path: { $handle: 'handle-1' },
    key_password: 'made-up words',
    session_only: true,
    jump_host: 'jump.example.com',
    jump_port: 22,
    jump_user: null,
  });
});

it('checks a new server by itself, and trusts its key only after a click', async () => {
  let now = server({ state: 'not_checked', check: null, known_key: null, checked_at: null });
  const engine = playEngine({
    'GET /server-1': () => [200, now],
    'POST /server-1/check': () => {
      now = {
        ...now,
        state: 'confirm_key',
        key_to_confirm: {
          at: 'gpu.example.com',
          kind: 'ED25519',
          fingerprint: KEY,
          is_jump_host: false,
        },
      };
      return [200, now];
    },
    'POST /server-1/confirm-key': () => {
      now = server();
      return [200, now];
    },
  });
  openServer('check=1');
  await screen.findByText('Is this really gpu.example.com?');
  expect(screen.getByText(KEY)).toBeTruthy();
  expect(screen.getByText(/ssh_host_ed25519_key.pub/)).toBeTruthy();
  expect(engine.asked('POST', '/server-1/check')).toHaveLength(1);
  expect(engine.asked('POST', '/server-1/confirm-key')).toHaveLength(0);
  press(/Trust this key/);
  await screen.findByText('What the last check found');
  expect(engine.asked('POST', '/server-1/confirm-key')).toEqual([{ fingerprint: KEY }]);
});

it('warns about a changed key, and asks once more before it trusts the new one', async () => {
  const engine = playEngine({
    'GET /server-1': () => [
      200,
      server({
        state: 'key_changed',
        problem: 'The key of the server has changed.',
        key_to_confirm: {
          at: 'gpu.example.com',
          kind: 'ED25519',
          fingerprint: 'SHA256:other',
          is_jump_host: false,
        },
      }),
    ],
    'POST /server-1/confirm-key': () => [200, server()],
  });
  openServer();
  await screen.findByText('The app refuses to connect to gpu.example.com.');
  // Nothing on this screen can reach the server before that.
  expect(screen.queryByText('Training software')).toBeNull();
  press('Trust the new key');
  const question = await screen.findByRole('alertdialog');
  expect(engine.asked('POST')).toHaveLength(0);
  fireEvent.click(within(question).getByRole('button', { name: /I have asked/ }));
  await waitFor(() => expect(engine.asked('POST')).toEqual([{ fingerprint: 'SHA256:other' }]));
});

it('lets the user choose the GPU', async () => {
  let now = server();
  const engine = playEngine({
    'GET /server-1': () => [200, now],
    'PUT /server-1/gpu': (body) => {
      now = server(body as Partial<GpuServer>);
      return [200, now];
    },
  });
  openServer();
  const choice = (await screen.findByLabelText('GPU for runs')) as HTMLSelectElement;
  expect(choice.selectedOptions[0]?.text).toBe('One that nobody uses');
  fireEvent.change(choice, { target: { value: 'GPU-b' } });
  await waitFor(() => expect(choice.value).toBe('GPU-b'));
  fireEvent.change(choice, { target: { value: 'any' } });
  await waitFor(() => expect(engine.asked('PUT')).toEqual([{ gpu_id: 'GPU-b' }, { gpu_id: null }]));
});

it('installs the software after a question, and shows how far it is', async () => {
  let now = server({ state: 'no_software' });
  playEngine({
    'GET /server-1': () => [200, now],
    'POST /server-1/software': () => {
      now = {
        ...now,
        installing: { step: 'Sending to the server', done_bytes: 1e9, total_bytes: 3.3e9 },
      };
      return [202, now];
    },
  });
  openServer();
  fireEvent.click(await screen.findByRole('button', { name: 'Install version 2026.12.2' }));
  const question = await screen.findByRole('alertdialog');
  expect(within(question).getByText(/The server needs no internet/)).toBeTruthy();
  expect(within(question).getByText('files.example.com, packs.example.com')).toBeTruthy();
  fireEvent.click(within(question).getByRole('button', { name: 'Allow and install' }));
  await screen.findByText('1 GB of 3.3 GB');
  expect(screen.getByRole('button', { name: 'Cancel the installation' })).toBeTruthy();
});

it('shows what is on the server, and does not remove what a run needs', async () => {
  const run: ServerFile = {
    path: 'runs/run-1',
    kind: 'run',
    name: 'run-1',
    bytes: 5e6,
    files: 4,
    in_use: true,
  };
  const old: ServerFile = { ...run, path: 'runs/run-0', name: 'run-0', in_use: false };
  const engine = playEngine({
    'GET /server-1': () => [200, server()],
    'GET /server-1/files': () => [200, { items: [run, old] }],
    'POST /server-1/files/remove': () => [200, { items: [] }],
  });
  openServer();
  fireEvent.click(await screen.findByRole('button', { name: 'List them now' }));
  await screen.findByText('Data of 2 runs is on the server.');
  expect(
    screen.getByRole('button', { name: 'Remove runs/run-1' }).getAttribute('aria-disabled'),
  ).toBe('true');
  press('Remove runs/run-0');
  const question = await screen.findByRole('alertdialog');
  fireEvent.click(within(question).getByRole('button', { name: 'Remove from the server' }));
  await screen.findByText('No data of a run is on the server.');
  expect(engine.asked('POST')).toEqual([{ path: 'runs/run-0' }]);
});

it('does not remove a server that a run needs', async () => {
  playEngine({ 'GET /server-1': () => [200, server({ runs: ['Claims'] })] });
  openServer();
  const remove = await screen.findByRole('button', { name: 'Remove this server' });
  expect(remove.getAttribute('aria-disabled')).toBe('true');
  expect(screen.getByText(/These runs still need it: Claims/)).toBeTruthy();
});

it('says why a server cannot be removed, and offers to forget it anyway', async () => {
  const engine = playEngine({
    'GET /server-1': () => [200, server()],
    'DELETE /server-1?also_there=true&anyway=false': () => [
      503,
      {
        title: 'x',
        status: 503,
        code: 'compute.server_unreachable',
        detail: 'The server does not answer.',
        next_step: 'Try again later.',
      },
    ],
    'DELETE /server-1?also_there=false&anyway=true': () => [204, null],
  });
  openServer();
  fireEvent.click(await screen.findByRole('button', { name: 'Remove this server' }));
  const question = await screen.findByRole('alertdialog');
  const remove = within(question).getByRole('button', { name: 'Remove the server' });
  fireEvent.click(remove);
  await within(question).findByText('The server does not answer.');
  fireEvent.click(within(question).getByLabelText(/First delete everything/));
  fireEvent.click(within(question).getByLabelText(/Also when files of ended runs/));
  fireEvent.click(remove);
  await waitFor(() => expect(engine.asked('DELETE')).toHaveLength(2));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
});

it('says that a GPU is unknown before the first check', () => {
  expect(gpusOf(server({ check: null }))).toBe('not known before the first check');
  expect(gpusOf(server({ check: { ...check, machine: { ...check.machine, gpus: [] } } }))).toBe(
    'none found',
  );
});
