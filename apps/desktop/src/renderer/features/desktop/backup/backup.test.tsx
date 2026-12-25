import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { BackupState } from '../../../../preload/contract';
import { BackupCard } from './BackupCard';
import { BackupNews } from './BackupNews';
import { RestoreButton } from './Restore';

// jsdom has no dialogs.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const NOTHING: BackupState = {
  available: true,
  workspace: { id: 'w1', name: 'Contracts' },
  models: [],
  last: null,
  remind: false,
  canSchedule: true,
  schedule: null,
  work: null,
  problem: null,
  checked: null,
  restored: null,
};
const MODELS = [
  { name: 'Qwen', bytes: 8_000_000_000, canLoadAgain: true },
  { name: 'My own', bytes: 2_000_000_000, canLoadAgain: false },
];
const PASSWORD = 'correct horse battery';

let state: BackupState;
let tell: (state: BackupState) => void;
const spies = {
  make: vi.fn(),
  schedule: vi.fn(),
  remindLater: vi.fn(),
  check: vi.fn(),
  restore: vi.fn(),
  cancel: vi.fn(),
  forget: vi.fn(),
};
const choose = vi.fn();
const chooseSave = vi.fn();

beforeEach(() => {
  state = NOTHING;
  const listeners = new Set<(state: BackupState) => void>();
  tell = (next) => {
    state = next;
    act(() => {
      for (const listener of listeners) listener(next);
    });
  };
  for (const spy of Object.values(spies)) spy.mockReset().mockImplementation(async () => state);
  choose.mockReset().mockResolvedValue([{ id: 'h1', kind: 'file', name: 'a.nxbackup', size: 5e6 }]);
  chooseSave.mockReset().mockResolvedValue({ id: 'h2', kind: 'save', name: 'a.nxbackup' });
  window.nx = {
    files: { choose, chooseSave },
    backups: {
      ...spies,
      state: async () => state,
      onState: (listener: (state: BackupState) => void) => {
        listeners.add(listener);
        return () => listeners.delete(listener);
      },
    },
  } as unknown as NonNullable<typeof window.nx>;
});
afterEach(() => {
  cleanup();
  delete window.nx;
});

const button = (name: RegExp) => screen.findByRole('button', { name });
async function type(label: RegExp, text: string): Promise<void> {
  fireEvent.change(await screen.findByLabelText(label), { target: { value: text } });
}

it('is not there in a browser, and needs an open workspace and an engine that can do it', async () => {
  state = { ...NOTHING, workspace: null };
  const { container } = render(<BackupCard />);
  await act(async () => {});
  expect(container.textContent).toBe('');
  cleanup();
  state = { ...NOTHING, available: false };
  render(
    <>
      <BackupCard />
      <BackupNews />
      <RestoreButton onRestored={() => {}} />
    </>,
  );
  await act(async () => {});
  expect(document.body.textContent).toBe('');
  delete window.nx;
  render(<RestoreButton onRestored={() => {}} />);
  expect(document.body.textContent).toBe('');
});

it('asks for a good password twice, and says that it cannot be replaced', async () => {
  state = { ...NOTHING, models: MODELS };
  render(<BackupCard />);
  expect(await screen.findByText(/There is no backup of this workspace yet/)).toBeTruthy();
  fireEvent.click(await button(/Make a backup now/));
  expect(screen.getByText(/nobody can open it any more/)).toBeTruthy();
  // This one is not in the backup, and the app cannot load it again.
  expect(screen.getByText(/keep that folder as well/)).toBeTruthy();

  await type(/Password for/, 'short');
  await type(/again/, 'other');
  fireEvent.click(await button(/Choose the place and start/));
  expect(await screen.findByText(/at least 12 characters/)).toBeTruthy();
  expect(screen.getByText(/not the same password/)).toBeTruthy();
  expect(chooseSave).not.toHaveBeenCalled();

  await type(/Password for/, PASSWORD);
  await type(/again/, PASSWORD);
  fireEvent.click(screen.getByLabelText(/Also save the base models \(10 GB\)/));
  fireEvent.click(await button(/Choose the place and start/));
  await vi.waitFor(() =>
    expect(spies.make).toHaveBeenCalledWith('h2', { password: PASSWORD, withModels: true }),
  );
  expect(chooseSave.mock.calls[0]?.[0].suggestedName).toMatch(
    /^Contracts \d{4}-\d\d-\d\d\.nxbackup$/,
  );
});

it('shows how far it is, a way to stop, and what went wrong', async () => {
  render(<BackupCard />);
  await button(/Make a backup now/);
  tell({
    ...NOTHING,
    work: { step: 'saving', progress: { done: 1e9, total: 4e9 }, waitingFor: null },
  });
  expect(screen.getByRole('status').textContent).toContain('1 GB of 4 GB');
  fireEvent.click(await button(/^Stop$/));
  expect(spies.cancel).toHaveBeenCalled();
  tell({
    ...NOTHING,
    problem: { status: 507, code: 'backup.disk_full', detail: 'Full.', next_step: 'Free some.' },
  });
  expect(screen.getByRole('alert').textContent).toContain('Free some.');
});

it('sets up regular backups, shows their problem, and stops them', async () => {
  choose.mockResolvedValue([{ id: 'h3', kind: 'folder', name: 'USB' }]);
  render(<BackupCard />);
  fireEvent.click(await button(/Make backups regularly/));
  fireEvent.click(await button(/Choose a folder/));
  expect(await screen.findByText('USB')).toBeTruthy();
  fireEvent.click(screen.getByLabelText(/Every day/));
  await type(/Password for/, PASSWORD);
  await type(/again/, PASSWORD);
  fireEvent.click(await button(/Start these backups/));
  await vi.waitFor(() =>
    expect(spies.schedule).toHaveBeenCalledWith('h3', {
      password: PASSWORD,
      withModels: false,
      every: 'day',
    }),
  );
  tell({
    ...NOTHING,
    schedule: {
      every: 'day',
      withModels: false,
      folder: 'USB',
      problem: { status: 404, code: 'x', detail: 'The disk is gone.', next_step: 'Plug it in.' },
    },
  });
  expect(screen.getByText(/every day in the folder/)).toBeTruthy();
  expect(screen.getByRole('alert').textContent).toContain('Plug it in.');
  fireEvent.click(await button(/Stop regular backups/));
  expect(spies.schedule).toHaveBeenLastCalledWith(null, null);
});

it('reminds in the top bar and in the settings', async () => {
  state = {
    ...NOTHING,
    remind: true,
    last: { at: '2026-03-01T10:00:00Z', name: 'a.nxbackup', bytes: 5e6, leftOut: MODELS },
  };
  render(
    <>
      <BackupNews />
      <BackupCard />
    </>,
  );
  const link = await screen.findByRole('link', { name: /The last backup is old/ });
  expect(link.getAttribute('href')).toBe('#/settings');
  expect(screen.getByText(/more than 7 days old/)).toBeTruthy();
  fireEvent.click(await button(/Remind me in 7 days/));
  expect(spies.remindLater).toHaveBeenCalled();
});

it('restores only what was checked, into a new workspace', async () => {
  const onRestored = vi.fn();
  render(<RestoreButton onRestored={onRestored} />);
  fireEvent.click(await button(/Restore a backup/));
  const dialog = screen.getByRole('dialog');
  fireEvent.click(await button(/Choose the file/));
  expect(await within(dialog).findByText(/a\.nxbackup/)).toBeTruthy();
  await type(/Password of the backup/, 'wrong');
  spies.check.mockImplementation(async () => {
    tell({
      ...NOTHING,
      problem: { status: 409, code: 'x', detail: 'This password is wrong.', next_step: 'Again.' },
    });
    return state;
  });
  fireEvent.click(await button(/Check the backup/));
  await vi.waitFor(() => expect(spies.check).toHaveBeenCalledWith('h1', 'wrong'));
  expect(await screen.findByText(/This password is wrong/)).toBeTruthy();
  expect(within(dialog).getByText(/a\.nxbackup/)).toBeTruthy(); // No need to choose it again.
  expect(screen.queryByRole('button', { name: /Restore as/ })).toBeNull();

  const checked = {
    app: '1.2.3',
    madeAt: '2026-03-01T10:00:00Z',
    name: 'Contracts',
    bytes: 5e6,
    leftOut: MODELS,
  };
  tell({ ...NOTHING, checked });
  expect(within(dialog).getByText(/Version 1\.2\.3 of the app made it/)).toBeTruthy();
  expect(within(dialog).getByText(/The app can load it again/)).toBeTruthy();
  fireEvent.click(await button(/Restore as a new workspace/));
  await vi.waitFor(() => expect(spies.restore).toHaveBeenCalledWith(null));
  tell({ ...NOTHING, work: { step: 'opening', progress: null, waitingFor: 'Training runs.' } });
  expect(within(dialog).getByRole('status').textContent).toContain('Training runs.');
  expect(onRestored).not.toHaveBeenCalled();
  tell({
    ...NOTHING,
    restored: { workspaceId: 'w2', secrets: [], needsRecoveryKey: false, leftOut: [] },
  });
  expect(onRestored).toHaveBeenCalled();
});

it('lists afterwards what the user has to enter and load again', async () => {
  state = {
    ...NOTHING,
    restored: {
      workspaceId: 'w2',
      secrets: [{ label: 'SharePoint of HR', route: '/sources/1' }],
      needsRecoveryKey: true,
      leftOut: MODELS,
    },
  };
  render(<BackupNews />);
  const dialog = await screen.findByRole('dialog');
  const link = within(dialog).getByRole('link', { name: 'SharePoint of HR' });
  expect(link.getAttribute('href')).toBe('#/sources/1');
  expect(dialog.textContent).toContain('Make a recovery key now');
  expect(dialog.textContent).toContain('Qwen');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Continue' }));
  expect(spies.forget).toHaveBeenCalled();
});
