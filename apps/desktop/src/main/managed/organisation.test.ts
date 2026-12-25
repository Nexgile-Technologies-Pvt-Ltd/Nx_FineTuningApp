// @vitest-environment node
import { describe, expect, it } from 'vitest';

import type { OrganisationState, UpdateSettings } from '../../preload/contract';
import { backupPlace, Organisation } from './organisation';
import type { PolicyText } from './reader';
import { managedUpdates } from './updates';

const values = (said: Record<string, unknown>): PolicyText => ({ kind: 'values', values: said });

async function begin(first: PolicyText, before = false) {
  const computer = {
    said: first,
    wasSet: before,
    isReplaced: false,
    notes: [] as string[],
    states: [] as unknown[],
  };
  const organisation = await Organisation.begin({
    platform: 'linux',
    read: async () => computer.said,
    wasSet: {
      get: () => computer.wasSet,
      set: (value) => {
        computer.wasSet = value;
      },
    },
    isReplaced: () => computer.isReplaced,
    changed: (state: OrganisationState) => computer.states.push(state),
    note: (text) => computer.notes.push(text),
  });
  return { computer, organisation };
}

describe('What the organisation has set', () => {
  it('is nothing on most computers', async () => {
    const { computer, organisation } = await begin(values({}));
    expect(organisation.state()).toEqual({ settings: [], isChanged: false, isReplaced: false });
    expect(organisation.engineVariables()).toEqual({});
    expect(computer.notes).toEqual([]);
  });

  it('stays as it was at the start, and the app says when the next start brings something else', async () => {
    const { computer, organisation } = await begin(values({ UpdateMode: 'off' }));
    computer.said = values({ UpdateMode: 'automatic' });
    await organisation.look();
    expect(organisation.values).toEqual({ UpdateMode: 'off' });
    expect(computer.states).toEqual([
      {
        settings: [{ name: 'UpdateMode', value: 'off', isValid: true }],
        isChanged: true,
        isReplaced: false,
      },
    ]);
    await organisation.look();
    expect(computer.states).toHaveLength(1);

    computer.said = { kind: 'failed', reason: 'ETIMEDOUT' };
    await organisation.look();
    expect(computer.states).toHaveLength(1);

    computer.said = values({ UpdateMode: 'off' });
    await organisation.look();
    expect(computer.states.at(-1)).toMatchObject({ isChanged: false });
  });

  it('says so too when the organisation sets something for the first time, or takes it all back', async () => {
    const free = await begin(values({}));
    free.computer.said = values({ UpdateDelayDays: 3 });
    await free.organisation.look();
    expect(free.organisation.state().isChanged).toBe(true);

    const managed = await begin(values({ UpdateDelayDays: 3 }));
    managed.computer.said = values({});
    await managed.organisation.look();
    expect(managed.organisation.state().isChanged).toBe(true);
  });

  it('tells once that another version was installed while the app runs', async () => {
    const { computer, organisation } = await begin(values({}));
    await organisation.look();
    expect(computer.states).toEqual([]);
    computer.isReplaced = true;
    await organisation.look();
    await organisation.look();
    expect(computer.states).toEqual([{ settings: [], isChanged: false, isReplaced: true }]);
  });

  it('goes to the engine, and names what is not set', async () => {
    const { organisation } = await begin(
      values({ AllowedHosts: ['nx.example.com'], TeamServer: 'http://nx.example.com' }),
    );
    expect(JSON.parse(organisation.engineVariables()['NX_MANAGED_SETTINGS'] ?? '')).toEqual({
      allowed_hosts: ['nx.example.com'],
      model_store: null,
      team_server: '',
      update_address: null,
    });
  });

  it('has notes for the log, with names and without values', async () => {
    const { computer } = await begin(
      values({ UpdateMode: 'never', ModelStore: 'https://a.example' }),
    );
    expect(computer.notes).toEqual([
      'The organisation has set UpdateMode, ModelStore.',
      'The organisation has set UpdateMode, but it has to be automatic, ask or off. The safe value counts.',
    ]);
  });

  it('is unknown when the reader does not run: free, unless there was a policy before', async () => {
    const failed: PolicyText = { kind: 'failed', reason: 'ENOENT' };
    const free = await begin(failed);
    expect(free.organisation.state().settings).toEqual([]);
    expect(free.computer.wasSet).toBe(false);

    const managed = await begin(values({ UpdateMode: 'ask' }));
    expect(managed.computer.wasSet).toBe(true);
    const later = await begin(failed, managed.computer.wasSet);
    expect(later.organisation.values.UpdateMode).toBe('off');
    expect(later.organisation.state().settings).toHaveLength(7);
  });
});

describe('The settings of the updates', () => {
  const USUAL: UpdateSettings = {
    mode: 'ask',
    address: 'https://nexgile.example',
    delayDays: 0,
    stayOn: '',
  };
  const settings = (own: UpdateSettings | null, managed: Parameters<typeof managedUpdates>[0]) => {
    const file = { own };
    const parts = {
      get: () => file.own,
      set: (value: UpdateSettings) => {
        file.own = value;
      },
    };
    return { file, updates: managedUpdates(managed, parts, USUAL) };
  };

  it('cannot be changed where they are locked, and come back when the policy is gone', () => {
    const own: UpdateSettings = {
      mode: 'automatic',
      address: 'https://my.example',
      delayDays: 5,
      stayOn: '',
    };
    const { file, updates } = settings(own, {
      UpdateMode: 'ask',
      UpdateAddress: 'https://it.example',
    });
    expect(updates.get()).toEqual({ ...own, mode: 'ask', address: 'https://it.example' });
    updates.set({ mode: 'off', address: 'https://other.example', delayDays: 9, stayOn: '1.2.3' });
    expect(updates.get()).toEqual({
      mode: 'ask',
      address: 'https://it.example',
      delayDays: 9,
      stayOn: '1.2.3',
    });
    // The next start, without a policy.
    expect(settings(file.own, {}).updates.get()).toEqual({ ...own, delayDays: 9, stayOn: '1.2.3' });
  });

  it('are the usual ones for a user who never changed them', () => {
    const { file, updates } = settings(null, { UpdateDelayDays: 14 });
    expect(updates.get()).toEqual({ ...USUAL, delayDays: 14 });
    expect(file.own).toBeNull();
  });
});

describe('The folder for backups', () => {
  const who = { user: 'ana', computer: 'PC-7' };

  it('puts in the names, and knows which part has to be there', () => {
    expect(backupPlace('/srv/backups/nx-{user}/{computer}', 'linux', who)).toEqual({
      base: '/srv/backups/',
      folder: '/srv/backups/nx-ana/PC-7',
    });
    expect(backupPlace(String.raw`\\files\backups\{user}`, 'win32', who)).toEqual({
      base: '\\\\files\\backups\\',
      folder: String.raw`\\files\backups\ana`,
    });
    expect(backupPlace('/srv/backups', 'linux', who)).toEqual({
      base: '/srv/backups',
      folder: '/srv/backups',
    });
    expect(backupPlace('', 'linux', who)).toBeNull();
  });

  it('cannot be left with a name', () => {
    const at = (user: string) =>
      backupPlace('/srv/{user}/nx', 'linux', { user, computer: '' })?.folder;
    expect(at('../../etc')).toBe('/srv/..-..-etc/nx');
    expect(at('..')).toBe('/srv/user/nx');
    expect(at('')).toBe('/srv/user/nx');
    expect(at('CORP\\ana')).toBe('/srv/CORP-ana/nx');
    expect(at('$&{computer}')).toBe('/srv/$&computer/nx');
  });
});
