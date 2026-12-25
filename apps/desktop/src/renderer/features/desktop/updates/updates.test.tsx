import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { UpdateSettings, UpdateState } from '../../../../preload/contract';
import { UpdatesCard } from './UpdatesCard';
import { VersionNews } from './VersionNews';

// jsdom has no dialogs.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const SETTINGS: UpdateSettings = {
  mode: 'ask',
  address: 'https://updates.example.com/app',
  delayDays: 0,
  stayOn: '',
};
const FOUND: NonNullable<UpdateState['found']> = {
  version: '1.1.0',
  builtAt: '2026-12-01T08:00:00Z',
  file: { name: 'Nx-1.1.0-win-x64.exe', size: 300_000_000 },
  held: null,
};

let state: UpdateState;
let tell: (state: UpdateState) => void;
let engineCalls: { method: string; path: string; body: unknown }[];
let answers: Record<string, unknown>;
let refuseAllow: boolean;
const spies = {
  change: vi.fn(),
  look: vi.fn(),
  load: vi.fn(),
  install: vi.fn(),
  fromFile: vi.fn(),
  goBack: vi.fn(),
  seen: vi.fn(),
};
const choose = vi.fn();

beforeEach(() => {
  engineCalls = [];
  answers = {};
  refuseAllow = false;
  state = {
    version: '1.0.0',
    settings: SETTINGS,
    blocked: null,
    step: 'idle',
    progress: null,
    lastLook: null,
    found: null,
    agreed: false,
    problem: null,
    previous: null,
    news: null,
  };
  for (const spy of Object.values(spies)) spy.mockReset().mockImplementation(async () => state);
  choose.mockReset().mockResolvedValue([{ id: 'handle-1', kind: 'file', name: 'x.exe' }]);
  window.nx = {
    request: async ({ method, path, body }: { method: string; path: string; body: string }) => {
      engineCalls.push({ method, path, body: body ? JSON.parse(body) : null });
      if (method === 'POST' && refuseAllow) {
        const refused = { status: 403, code: 'x', detail: 'No.', next_step: 'Ask IT.' };
        return {
          status: 403,
          contentType: 'application/problem+json',
          body: JSON.stringify(refused),
        };
      }
      const found = Object.entries(answers).find(([start]) => path.startsWith(start));
      return {
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(found?.[1] ?? {}),
      };
    },
    files: { choose },
    updates: {
      ...spies,
      state: async () => state,
      onState: (listener: (state: UpdateState) => void) => {
        tell = listener;
        return () => {};
      },
    },
  } as unknown as NonNullable<typeof window.nx>;
});
afterEach(() => {
  cleanup();
  delete window.nx;
});

async function show(change: Partial<UpdateState> = {}): Promise<void> {
  state = { ...state, ...change };
  render(<UpdatesCard />);
  await screen.findByText(new RegExp(`This is version ${state.version}`));
}
const button = (name: RegExp): HTMLElement => screen.getByRole('button', { name });

it('is not there in a browser', () => {
  delete window.nx;
  render(<UpdatesCard />);
  expect(document.body.textContent).toBe('');
});

it('loads a version only when the user says so, and then installs it', async () => {
  await show({ found: FOUND });
  expect(screen.getByRole('status').textContent).toContain('Version 1.1.0 of');
  fireEvent.click(button(/Load version 1\.1\.0 \(300 MB\)/));
  expect(spies.load).toHaveBeenCalled();
  tell({ ...state, step: 'loading', progress: { done: 150_000_000, total: 300_000_000 } });
  expect(await screen.findByText('150 MB of 300 MB')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Look for/ })).toBeNull();
  tell({ ...state, step: 'ready' });
  fireEvent.click(
    await screen.findByRole('button', { name: /Restart and install version 1\.1\.0/ }),
  );
  expect(spies.install).toHaveBeenCalled();
});

it.each([
  ['delay', { delayDays: 14 }, /waits until it is 14 days old/],
  ['stay_on', { stayOn: '1.0.9' }, /stays at version 1\.0\.9 at most/],
  ['did_not_work', {}, /did not work on this computer/],
] as const)('says why it waits: %s', async (held, settings, text) => {
  await show({ found: { ...FOUND, held }, settings: { ...SETTINGS, ...settings } });
  expect(screen.getByRole('status').textContent).toMatch(text);
});

it('says who has to install it when the folder belongs to an administrator', async () => {
  await show({ blocked: 'administrator', found: FOUND });
  expect(screen.getByText(/an administrator has to install a new version/)).toBeTruthy();
  expect(screen.getByRole('status').textContent).toContain('“Nx-1.1.0-win-x64.exe”');
  expect(screen.queryByRole('button', { name: /Load|Install|file/ })).toBeNull();
});

it('shows a server that is away as a note beside the settings', async () => {
  await show({
    problem: { status: 503, code: 'x', detail: 'It does not answer.', next_step: 'Nothing to do.' },
  });
  expect(screen.getByText('It does not answer.', { exact: false })).toBeTruthy();
  expect(button(/Look for a new version/)).toBeTruthy();
});

it('allows an address inside the network with a permission of its own', async () => {
  await show({
    settings: { ...SETTINGS, address: 'https://files.intern:8443/nx' },
    problem: {
      status: 403,
      code: 'desktop.update_address_internal',
      detail: 'files.intern is a computer inside your network.',
      next_step: 'Allow it.',
    },
  });
  fireEvent.click(button(/Allow this computer inside your network/));
  await waitFor(() => expect(spies.look).toHaveBeenCalled());
  expect(engineCalls).toEqual([
    {
      method: 'POST',
      path: '/api/v1/security/allowed-addresses',
      body: {
        host: 'files.intern',
        port: 8443,
        purpose: 'app_update',
        internal: true,
        note: 'Updates of this app',
      },
    },
  ]);
});

it('takes an installer from a file, and nothing when the user cancels', async () => {
  await show();
  choose.mockResolvedValueOnce([]);
  fireEvent.click(button(/Update from a file/));
  await waitFor(() => expect(choose).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(button(/Update from a file/).getAttribute('aria-busy')).toBeNull());
  expect(spies.fromFile).not.toHaveBeenCalled();
  fireEvent.click(button(/Update from a file/));
  await waitFor(() => expect(spies.fromFile).toHaveBeenCalledWith('handle-1'));
});

it('allows a new address when it is saved, and then asks it', async () => {
  await show({ settings: { ...SETTINGS, address: '' } });
  fireEvent.click(screen.getByRole('radio', { name: /Install it by itself/ }));
  fireEvent.click(button(/Save the update settings/));
  expect(await screen.findByText(/Enter where the new versions are/)).toBeTruthy();
  const address = screen.getByRole('textbox', { name: /Update address/ });
  fireEvent.change(address, { target: { value: 'http://updates.example.com' } });
  fireEvent.click(button(/Save the update settings/));
  expect(await screen.findByText(/has to start with https/)).toBeTruthy();
  expect(engineCalls).toEqual([]);

  fireEvent.change(address, { target: { value: ' https://new.example.com/app/ ' } });
  fireEvent.change(screen.getByRole('textbox', { name: /Wait before/ }), {
    target: { value: '7' },
  });
  fireEvent.click(button(/Save the update settings/));
  await waitFor(() => expect(spies.look).toHaveBeenCalled());
  expect(engineCalls.map(({ body }) => body)).toMatchObject([
    { host: 'new.example.com', port: 443, purpose: 'app_update', internal: false },
  ]);
  expect(spies.change).toHaveBeenCalledWith({
    mode: 'automatic',
    address: 'https://new.example.com/app',
    delayDays: 7,
    stayOn: '',
  });
});

it('changes nothing when the company forbids the address', async () => {
  refuseAllow = true;
  await show();
  fireEvent.change(screen.getByRole('textbox', { name: /Update address/ }), {
    target: { value: 'https://other.example.com' },
  });
  fireEvent.click(button(/Save the update settings/));
  expect(await screen.findByText('No.', { exact: false })).toBeTruthy();
  expect(spies.change).not.toHaveBeenCalled();
});

it('turns updates off without any request', async () => {
  await show();
  fireEvent.click(screen.getByRole('radio', { name: /Do not ask/ }));
  expect(screen.queryByRole('textbox')).toBeNull();
  fireEvent.click(button(/Save the update settings/));
  await waitFor(() =>
    expect(spies.change).toHaveBeenCalledWith(expect.objectContaining({ mode: 'off' })),
  );
  expect(spies.look).not.toHaveBeenCalled();
  expect(engineCalls).toEqual([]);
  tell({ ...state, settings: { ...SETTINGS, mode: 'off' } });
  await waitFor(() => expect(screen.queryByRole('button', { name: /Look for/ })).toBeNull());
  expect(button(/Update from a file/)).toBeTruthy();
});

const previous = { version: '0.9.0', updatedAt: '2026-12-20T08:00:00Z' };
const workspace = (id: string, name: string, open: boolean) => ({
  id,
  name,
  folder: `/${id}`,
  created_at: '2026-11-01T08:00:00Z',
  is_open: open,
});

it('says before it goes back what would be lost', async () => {
  answers = {
    '/api/v1/core/workspaces/one/backups': [
      { made_at: '2026-12-24T08:00:00Z', reason: 'daily', size_bytes: '1' },
      { made_at: '2026-12-20T08:01:00Z', reason: 'upgrade', size_bytes: '1' },
    ],
    // This one comes from an earlier update.
    '/api/v1/core/workspaces/two/backups': [
      { made_at: '2026-11-20T08:01:00Z', reason: 'upgrade', size_bytes: '1' },
    ],
    '/api/v1/core/workspaces': [workspace('one', 'Claims', true), workspace('two', 'HR', false)],
    '/api/v1/security/activity': {
      items: [
        { action: 'datasets.version_frozen' },
        { action: 'datasets.version_frozen' },
        { action: 'training.run_started' },
      ],
      next_cursor: null,
    },
  };
  await show({ previous });
  fireEvent.click(button(/Go back to version 0\.9\.0/));
  const dialog = await screen.findByRole('alertdialog');
  expect(await within(dialog).findByText(/3 changes since then/)).toBeTruthy();
  const [item, ...others] = within(dialog).getAllByRole('listitem');
  expect(others).toEqual([]);
  expect(item?.textContent).toMatch(/^Claims: copy of .* version frozen, run started\.$/);
  expect(spies.goBack).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Go back to version 0.9.0' }));
  await waitFor(() => expect(spies.goBack).toHaveBeenCalled());
});

it('says that nothing is lost when the update did not change the workspaces', async () => {
  answers = {
    '/api/v1/core/workspaces/one/backups': [],
    '/api/v1/core/workspaces': [workspace('one', 'Claims', true)],
  };
  await show({ previous });
  fireEvent.click(button(/Go back to version 0\.9\.0/));
  expect(await screen.findByText(/Nothing is lost/)).toBeTruthy();
});

it('tells once that the app returned by itself, and which copies it used', async () => {
  state = {
    ...state,
    news: {
      kind: 'went_back',
      from: '1.1.0',
      to: '1.0.0',
      asked: false,
      reason: 'core.upgrade_failed',
      restored: [{ name: 'Claims', copyFrom: '2026-12-25T07:59:00Z' }],
      failed: ['HR'],
    },
  };
  render(<VersionNews />);
  const dialog = await screen.findByRole('dialog', { name: 'The app is back at version 1.0.0' });
  expect(dialog.textContent).toContain('Version 1.1.0 did not work on this computer');
  expect(dialog.textContent).toMatch(/Claims: copy of/);
  expect(dialog.textContent).toContain('This version cannot open: HR.');
  expect(dialog.textContent).toContain('core.upgrade_failed');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Continue' }));
  expect(spies.seen).toHaveBeenCalled();
});

it('shows a link in the top bar while a new version waits for the user', async () => {
  state = { ...state, found: FOUND };
  render(<VersionNews />);
  expect((await screen.findByRole('link')).textContent).toBe('Version 1.1.0 is available');
  tell({ ...state, found: { ...FOUND, held: 'delay' } });
  await waitFor(() => expect(screen.queryByRole('link')).toBeNull());
});
