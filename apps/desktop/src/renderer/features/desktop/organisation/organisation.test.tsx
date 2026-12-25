import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  BackupState,
  ManagedSetting,
  OrganisationState,
  UpdateState,
} from '../../../../preload/contract';
import { BackupCard } from '../backup/BackupCard';
import { ServersCard } from '../servers/ServersCard';
import { UpdatesCard } from '../updates/UpdatesCard';
import { OrganisationCard, OrganisationNews } from './Organisation';

// jsdom has no dialogs.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const setting = (
  name: ManagedSetting['name'],
  value: ManagedSetting['value'],
  isValid = true,
): ManagedSetting => ({ name, value, isValid });

const UPDATES: UpdateState = {
  version: '1.0.0',
  settings: { mode: 'ask', address: 'https://it.example.com/nx', delayDays: 14, stayOn: '' },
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
const BACKUPS: BackupState = {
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
const SERVER = {
  id: '0193f000-0000-7000-8000-000000000001',
  name: 'nx.example.com',
  address: 'https://nx.example.com',
  version: '0.1.0',
  signIn: 'people' as const,
  isSignedIn: false,
  person: null,
  endsAt: null,
  isManaged: true,
};

let settings: ManagedSetting[];
let updates: UpdateState;
let servers: (typeof SERVER)[];
let tell: (state: OrganisationState) => void;
const change = vi.fn(async () => updates);
const make = vi.fn(async () => BACKUPS);
const schedule = vi.fn(async () => BACKUPS);
const chooseSave = vi.fn();

beforeEach(() => {
  settings = [];
  updates = UPDATES;
  servers = [];
  const onState = () => () => {};
  window.nx = {
    organisation: {
      state: async () => ({ settings, isChanged: false, isReplaced: false }),
      onState: (listener: typeof tell) => {
        tell = listener;
        return () => {};
      },
    },
    updates: { state: async () => updates, look: async () => updates, onState, change },
    backups: { state: async () => BACKUPS, onState, make, schedule },
    servers: {
      state: async () => ({ current: null, servers, signIn: null, copyOf: null }),
      onState,
    },
    files: { chooseSave },
  } as unknown as NonNullable<typeof window.nx>;
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.nx = undefined;
});

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));

describe('the card on the settings screen', () => {
  it('names each setting that the organisation has set', async () => {
    settings = [
      setting('UpdateMode', 'off'),
      setting('UpdateDelayDays', 1),
      setting('AllowedHosts', ['nx.example.com', '*.example.org']),
      setting('ModelStore', ''),
    ];
    render(<OrganisationCard />);
    await screen.findByRole('heading', { name: 'Set by your organisation' });
    screen.getByText(/Your organisation brings them/);
    screen.getByText('1 day');
    screen.getByText('nx.example.com, *.example.org');
    screen.getByText('Nowhere. Only from files');
    expect(screen.queryByText('Some of it does not work')).toBeNull();
  });

  it('says which value does not work', async () => {
    settings = [setting('UpdateMode', 'off', false), setting('AllowedHosts', [], false)];
    render(<OrganisationCard />);
    await screen.findByText('Some of it does not work');
    screen.getByText(/the value for UpdateMode, AllowedHosts/);
    screen.getByText('No other computer');
  });

  it('is not there on a computer that nobody manages, and not in a browser', async () => {
    const { container, unmount } = render(<OrganisationCard />);
    await act(async () => {});
    expect(container.textContent).toBe('');
    unmount();
    window.nx = undefined;
    const browser = render(<OrganisationCard />);
    await act(async () => {});
    expect(browser.container.textContent).toBe('');
  });
});

it('a change while the app is open is told above every screen', async () => {
  const { container } = render(<OrganisationNews />);
  await act(async () => {});
  expect(container.textContent).toBe('');
  act(() => tell({ settings, isChanged: true, isReplaced: false }));
  screen.getByText('Your organisation has changed settings of this app');
  screen.getByText(/They count from the next start/);
  act(() => tell({ settings, isChanged: false, isReplaced: false }));
  expect(container.textContent).toBe('');
  act(() => tell({ settings, isChanged: true, isReplaced: true }));
  screen.getByText('A new version of this app was installed');
});

describe('a locked setting on its own screen', () => {
  it('shows what is set for updates, and leaves the rest to the user', async () => {
    settings = [
      setting('UpdateMode', 'ask'),
      setting('UpdateAddress', 'https://it.example.com/nx'),
      setting('UpdateDelayDays', 14),
    ];
    render(<UpdatesCard />);
    expect(await screen.findAllByText('Set by your organisation')).toHaveLength(3);
    screen.getByText('The app tells you, and waits');
    screen.getByText('https://it.example.com/nx');
    screen.getByText('14 days');
    expect(screen.queryByRole('radio')).toBeNull();
    expect(screen.queryByLabelText(/Update address/)).toBeNull();
    fireEvent.change(screen.getByLabelText(/Stay at this version/), { target: { value: '1.4.2' } });
    press('Save the update settings');
    await waitFor(() => expect(change).toHaveBeenCalledOnce());
  });

  it('says that the organisation brings new versions itself', async () => {
    updates = { ...UPDATES, blocked: 'organisation' };
    render(<UpdatesCard />);
    await screen.findByText(/Your organisation has turned updates off/);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('makes a backup without a question for the place', async () => {
    settings = [setting('BackupFolder', '/srv/backups/{user}')];
    render(<BackupCard />);
    await screen.findByText('/srv/backups/{user}');
    press('Make a backup now');
    fireEvent.change(await screen.findByLabelText('Password for the backup'), {
      target: { value: 'correct horse battery' },
    });
    fireEvent.change(screen.getByLabelText(/again/i), {
      target: { value: 'correct horse battery' },
    });
    press('Make the backup');
    await waitFor(() =>
      expect(make).toHaveBeenCalledWith(null, {
        password: 'correct horse battery',
        withModels: false,
      }),
    );
    expect(chooseSave).not.toHaveBeenCalled();
  });

  it('blocks backups when the place does not work, and says why', async () => {
    settings = [setting('BackupFolder', '', false)];
    render(<BackupCard />);
    await screen.findByText('No place, so there are none');
    expect(screen.getByRole('button', { name: /Make a backup now/ })).toHaveProperty(
      'ariaDisabled',
      'true',
    );
    screen.getAllByText('Your organisation has set no place for backups that works.');
  });

  it('takes away “Add” and “Remove” of team servers', async () => {
    settings = [setting('TeamServer', 'https://nx.example.com')];
    servers = [SERVER];
    render(<ServersCard />);
    await screen.findByText('Set by your organisation');
    expect(screen.queryByRole('button', { name: 'Add a team server' })).toBeNull();
    press('More');
    expect(screen.getByRole('menuitem', { name: /Remove/ }).getAttribute('aria-disabled')).toBe(
      'true',
    );
  });

  it('says that no team server is used', async () => {
    settings = [setting('TeamServer', '')];
    render(<ServersCard />);
    await screen.findByText('Your organisation has set that this app uses none.');
  });
});
