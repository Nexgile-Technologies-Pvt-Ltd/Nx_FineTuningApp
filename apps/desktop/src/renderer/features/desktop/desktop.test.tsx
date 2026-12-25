import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FileHandle } from '../../../preload/contract';
import type { Bridge } from '../../../shared/bridge';
import feature from './feature';
import { TopBar } from './TopBar';
import { MissingWorkspace, NoWorkspace, UnsafeWorkspace } from './workspaces/NoWorkspace';
import * as workspacesScreen from './workspaces/WorkspacesScreen';

const { WorkspacesScreen } = workspacesScreen;

// jsdom has no dialogs.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const claims = {
  id: '0193f000-0000-7000-8000-000000000001',
  name: 'Claims',
  folder: '/home/ada/workspaces/1',
  created_at: '2026-12-25T09:00:00Z',
  is_open: true,
};
const legal = { ...claims, id: '0193f000-0000-7000-8000-000000000002', name: 'Legal' };
Object.assign(legal, { folder: '/data/legal', is_open: false });
const lost = { id: null, name: null, folder: '/data/old place', created_at: null, is_open: false };

type Answer = (body: unknown) => [status: number, body: unknown];
let sent: { route: string; body: unknown }[];
let routes: Record<string, Answer>;
const chosen: FileHandle = { id: 'handle-1', kind: 'folder', name: 'Big disk' };
const files = {
  choose: vi.fn(async () => [chosen] as FileHandle[]),
  chooseSave: vi.fn(),
  fromDrop: vi.fn(),
  release: vi.fn(async () => undefined),
};
const fine: Answer = () => [
  200,
  { folder: '/big/Claims', problem: null, free_bytes: '120000000000' },
];
const problem = (code: string, detail: string) => ({
  title: 'No',
  status: 409,
  code,
  detail,
  next_step: 'Choose another folder.',
});

beforeEach(() => {
  sent = [];
  routes = {
    'GET /core/workspaces': () => [200, []],
    'GET /core/status': () => [200, status()],
    'POST /core/workspaces/check-folder': fine,
    'POST /core/workspaces/open-folder': () => [200, claims],
    'POST /core/workspaces/forget-folder': () => [204, null],
  };
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const route = `${method} ${path.replace('/api/v1', '').split('?')[0]}`;
    const json: unknown = body ? JSON.parse(body) : null;
    if (method !== 'GET') sent.push({ route, body: json });
    const [code, answer] = routes[route]?.(json) ?? [404, problem('test.no_route', route)];
    return { status: code, contentType: 'application/json', body: JSON.stringify(answer) };
  });
  window.nx = { request, files };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  files.choose.mockReset().mockResolvedValue([chosen]);
  window.nx = undefined;
});

function status(real: string[] = []) {
  return {
    version: '0.1.0',
    modules: real.map((name) => ({ name, title: name, source: 'real' })),
    sample_data_from: [],
    workspace: claims,
    workspace_problem: null,
  };
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const requestsTo = (route: string) => sent.filter((one) => one.route === route);

describe('the first start', () => {
  it('creates a workspace in the usual folder, checks the computer, and opens the app', async () => {
    routes['POST /core/workspaces'] = () => [201, claims];
    routes['GET /core/status'] = () => [200, status(['compute'])];
    routes['GET /compute/probe'] = () => [
      200,
      {
        checked_at: '2026-12-25T09:00:00Z',
        chosen_gpu_id: null,
        changes: [],
        notes: [],
        machine: {
          os: 'linux',
          os_version: 'Sample',
          architecture: 'x86_64',
          processor: 'Sample',
          cores: 8,
          memory_total_bytes: 32 * 1024 ** 3,
          memory_free_bytes: null,
          gpus: [],
        },
        verdicts: [
          { method: 'chat', model_size: '4B', parameters: 4e9, ability: 'runs' },
          { method: 'chat', model_size: '8B', parameters: 8e9, ability: 'runs_slowly' },
          { method: 'lora', model_size: '4B', parameters: 4e9, ability: 'does_not_run' },
        ],
      },
    ];
    const onSolved = vi.fn();
    render(<NoWorkspace onSolved={onSolved} />);
    const name = await screen.findByLabelText('Name');
    fireEvent.change(name, { target: { value: ' Claims ' } });
    press('Create workspace');
    await screen.findByRole('heading', { name: 'Your workspace is ready' });
    expect(requestsTo('POST /core/workspaces')).toEqual([
      { route: 'POST /core/workspaces', body: { name: 'Claims', folder: null } },
    ]);
    expect(await screen.findByText('32 GB')).toBeTruthy();
    expect(screen.getByText('Up to 8B')).toBeTruthy();
    expect(screen.getByText('Not on this computer')).toBeTruthy();
    expect(onSolved).not.toHaveBeenCalled();
    press('Start working');
    expect(onSolved).toHaveBeenCalledOnce();
  });

  it('puts the files into a new folder inside the one that the user chose', async () => {
    routes['POST /core/workspaces'] = () => [201, claims];
    render(<NoWorkspace onSolved={vi.fn()} />);
    fireEvent.click(await screen.findByLabelText('In a folder that you choose'));
    press('Choose a folder');
    expect(await screen.findByText('/big/Claims')).toBeTruthy();
    expect(screen.getByText(/120 GB are free/)).toBeTruthy();
    press('Create workspace');
    await screen.findByRole('heading', { name: 'Your workspace is ready' });
    const place = { $handle: 'handle-1', child: 'My workspace' };
    expect(requestsTo('POST /core/workspaces')[0]?.body).toEqual({
      name: 'My workspace',
      folder: place,
    });
    expect(files.release).toHaveBeenCalledWith(['handle-1']);
  });

  it.each([
    ['core.unsafe_folder', '/big is inside “OneDrive”, which is kept in sync.'],
    ['core.folder_read_only', 'The app may not write to /big.'],
    ['core.disk_full', 'The disk that holds /big is full.'],
  ])('warns before anything is created: %s', async (code, detail) => {
    routes['POST /core/workspaces/check-folder'] = () => [
      200,
      { folder: '/big/Claims', problem: problem(code, detail), free_bytes: '5' },
    ];
    render(<NoWorkspace onSolved={vi.fn()} />);
    fireEvent.click(await screen.findByLabelText('In a folder that you choose'));
    press('Choose a folder');
    await screen.findByRole('heading', { name: detail });
    press(/Create workspace/);
    expect(requestsTo('POST /core/workspaces')).toEqual([]);
  });

  it('lets the user choose when there are workspaces already', async () => {
    routes['GET /core/workspaces'] = () => [200, [legal]];
    routes[`POST /core/workspaces/${legal.id}/open`] = () => [200, legal];
    const onSolved = vi.fn();
    render(<NoWorkspace onSolved={onSolved} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open “Legal”' }));
    await waitFor(() => expect(onSolved).toHaveBeenCalledOnce());
  });
});

describe('a workspace that cannot open where it is', () => {
  it('asks where a folder is that was renamed or moved by hand', async () => {
    routes['GET /core/workspaces'] = () => [200, [lost, legal]];
    const onSolved = vi.fn();
    render(<MissingWorkspace onSolved={onSolved} />);
    expect(await screen.findByText('/data/old place')).toBeTruthy();
    press('Choose the folder');
    await waitFor(() => expect(onSolved).toHaveBeenCalledOnce());
    expect(sent).toEqual([
      { route: 'POST /core/workspaces/open-folder', body: { folder: { $handle: 'handle-1' } } },
      { route: 'POST /core/workspaces/forget-folder', body: { folder: '/data/old place' } },
    ]);
  });

  it('keeps the old place on the list when the chosen folder holds no workspace', async () => {
    routes['GET /core/workspaces'] = () => [200, [lost]];
    routes['POST /core/workspaces/open-folder'] = () => [
      404,
      problem('core.workspace_not_found', 'There is no workspace in /big.'),
    ];
    const onSolved = vi.fn();
    render(<MissingWorkspace onSolved={onSolved} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Choose the folder' }));
    await screen.findByRole('heading', { name: 'There is no workspace in /big.' });
    expect(requestsTo('POST /core/workspaces/forget-folder')).toEqual([]);
    expect(onSolved).not.toHaveBeenCalled();
  });

  it('does nothing when the user cancels the choice', async () => {
    routes['GET /core/workspaces'] = () => [200, [lost]];
    files.choose.mockResolvedValue([]);
    const onSolved = vi.fn();
    render(<MissingWorkspace onSolved={onSolved} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Choose the folder' }));
    await waitFor(() => expect(files.choose).toHaveBeenCalled());
    expect(sent).toEqual([]);
    expect(onSolved).not.toHaveBeenCalled();
  });

  it('moves one out of a synced folder', async () => {
    routes['GET /core/workspaces'] = () => [200, [{ ...claims, is_open: false }]];
    routes[`POST /core/workspaces/${claims.id}/move`] = () => [200, claims];
    routes[`POST /core/workspaces/${claims.id}/open`] = () => [200, claims];
    const onSolved = vi.fn();
    render(<UnsafeWorkspace onSolved={onSolved} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Choose a folder' }));
    await screen.findByText('/big/Claims');
    press('Move the workspace');
    await waitFor(() => expect(onSolved).toHaveBeenCalledOnce());
    expect(requestsTo(`POST /core/workspaces/${claims.id}/move`)[0]?.body).toEqual({
      folder: { $handle: 'handle-1', child: 'Claims' },
    });
  });
});

describe('the list of workspaces', () => {
  beforeEach(() => {
    routes['GET /core/workspaces'] = () => [200, [claims, legal, lost]];
  });

  const openMenu = async (name: RegExp) => {
    const row = await screen.findByRole('row', { name });
    fireEvent.click(within(row).getByRole('button', { name: 'More' }));
  };

  it('shows which one is open and which folder is missing', async () => {
    render(<WorkspacesScreen />);
    expect(await screen.findByText('Open now')).toBeTruthy();
    expect(screen.getByText('Folder is missing')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Open' })).toHaveLength(1);
    expect(screen.getByText('/data/legal')).toBeTruthy();
  });

  it('says why another one cannot be opened while a job runs', async () => {
    routes[`POST /core/workspaces/${legal.id}/open`] = () => [
      409,
      problem('core.workspace_busy', 'This would stop what is running now: Train Claims.'),
    ];
    render(<WorkspacesScreen />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open' }));
    await screen.findByRole('heading', { name: /This would stop what is running now/ });
  });

  it('renames one', async () => {
    routes[`PATCH /core/workspaces/${legal.id}`] = () => [200, legal];
    render(<WorkspacesScreen />);
    await openMenu(/Legal/);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }));
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Contracts' } });
    press('Rename');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(sent).toEqual([
      { route: `PATCH /core/workspaces/${legal.id}`, body: { name: 'Contracts' } },
    ]);
  });

  it('takes one off the list and says that its files stay', async () => {
    render(<WorkspacesScreen />);
    await openMenu(/old place/);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Take off this list' }));
    expect(await screen.findByText(/Its files stay where they are/)).toBeTruthy();
    press('Take off the list');
    await waitFor(() =>
      expect(sent).toEqual([
        { route: 'POST /core/workspaces/forget-folder', body: { folder: '/data/old place' } },
      ]),
    );
  });

  it('does not take the open one off the list', async () => {
    render(<WorkspacesScreen />);
    await openMenu(/Claims/);
    fireEvent.click(screen.getByRole('menuitem', { name: /Take off this list/ }));
    expect(screen.queryByText(/Its files stay/)).toBeNull();
  });
});

describe('the connection', () => {
  const online = (value: boolean) => {
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(value);
    fireEvent(window, new Event(value ? 'online' : 'offline'));
  };
  const connection = (host: string, state: string) => ({
    id: '0193f000-0000-7000-8000-000000000009',
    purpose: 'model_download',
    host,
    port: 443,
    started_at: '2026-12-25T09:00:00Z',
    ended_at: '2026-12-25T09:00:01Z',
    state,
    bytes_sent: 0,
    bytes_received: 0,
    refusal: null,
  });

  it('changes its label without a new start, and lists each step with its reason', async () => {
    online(true);
    render(<TopBar />);
    await screen.findByText('Claims');
    await screen.findByRole('button', { name: 'Online' });
    online(false);
    press('Offline');
    const panel = await screen.findByRole('dialog', { name: 'Connection' });
    await within(panel).findByText('Load an open model');
    within(panel).getByText(/Its files are large/);
    within(panel).getByText('Every model that was loaded once, or added from a folder.');
    expect(within(panel).getAllByRole('row').length).toBeGreaterThan(9);
  });

  it('says “blocked” and not “offline” when only an address does not answer', async () => {
    online(true);
    routes['GET /core/status'] = () => [200, status(['security'])];
    routes['GET /security/network-settings'] = () => [
      200,
      { offline: false, proxy: 'system', certificate_file: null },
    ];
    routes['GET /security/connections'] = () => [
      200,
      {
        items: [
          connection('models.example', 'failed'),
          connection('fine.example', 'done'),
          connection('fine.example', 'failed'),
          connection('new.example', 'refused'),
        ],
        next_cursor: null,
      },
    ];
    render(<TopBar />);
    fireEvent.click(await screen.findByRole('button', { name: 'Online' }));
    expect(await screen.findByText('Blocked or not answering')).toBeTruthy();
    expect(screen.getByText('models.example')).toBeTruthy();
    expect(screen.getByText('new.example')).toBeTruthy();
    expect(screen.queryByText(/fine\.example/)).toBeNull();
  });

  it('knows that somebody chose to work offline', async () => {
    online(true);
    routes['GET /core/status'] = () => [200, status(['security'])];
    routes['GET /security/network-settings'] = () => [
      200,
      { offline: true, proxy: 'system', certificate_file: null },
    ];
    routes['GET /security/connections'] = () => [200, { items: [], next_cursor: null }];
    render(<TopBar />);
    await screen.findByRole('button', { name: 'Working offline' });
  });
});

it('stands in for the simple screens of the frame', () => {
  expect(Object.keys(feature.problemScreens ?? {})).toEqual([
    'core.no_workspace',
    'core.workspace_not_found',
    'core.unsafe_folder',
    'desktop.server_signed_out',
    'desktop.server_away',
    'desktop.server_setup',
    'desktop.app_too_old',
  ]);
});
