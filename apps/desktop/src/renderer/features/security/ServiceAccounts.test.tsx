import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { type Answer, everything, open, playEngine } from './play-engine';
import { ServiceAccountsScreen, stateOf } from './ServiceAccountsScreen';

const CLAIMS = '01900000-0000-7000-8000-000000000001';

vi.mock('./projects', () => ({
  useProjectNames: () => ({
    all: [{ id: CLAIMS, name: 'Claims' }],
    nameOf: (id: string) => (id === CLAIMS ? 'Claims' : id),
  }),
}));

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const ID = '01900000-0000-7000-8000-0000000000a';
const inDays = (days: number) => new Date(Date.now() + days * 86_400_000).toISOString();
const key = {
  id: `${ID}5`,
  ending: 'w3Xq',
  made_by: 'Ben Osei',
  made_at: inDays(-5),
  ends_at: inDays(80),
  taken_back: false,
  used_at: inDays(-1),
  works: true,
};
const account = {
  id: `${ID}1`,
  name: 'Night upload',
  what_for: 'Brings the claims of the day',
  role: 'builder',
  role_title: 'Builder',
  project_id: CLAIMS,
  project: 'Claims',
  ends_at: inDays(200),
  has_ended: false,
  owner_id: `${ID}2`,
  owner: 'Ben Osei',
  stops_at: null as string | null,
  made_by: 'Lea Marin',
  made_at: inDays(-6),
  used_at: key.used_at,
  is_unused: false,
  is_mine: false,
  keys: [key],
};
const admin = { ...everything, people_sign_in: true };
const nobody = { everywhere: [], projects: [], people_sign_in: true };
const ana = {
  id: `${ID}3`,
  provider_id: `${ID}4`,
  name: 'Ana Diaz',
  email: 'ana@example.com',
  signed_in_at: inDays(-1),
  listed_id: null,
  waits: false,
  is_shared: false,
};
const custom = (title: string, rights: string[]) => ({
  id: title,
  key: `custom:${title}`,
  title,
  rights,
  business_units: [],
  data_classes: [],
  regions: [],
  made_by: 'Lea Marin',
});

const known = (accounts: Array<typeof account>, me: unknown = admin) => ({
  'GET /my-rights': (): Answer => [200, me],
  'GET /service-accounts': (): Answer => [200, { accounts, longest_days: 366 }],
  'GET /people': (): Answer => [200, { people: [ana], there_are_more: false, waiting: [] }],
  'GET /custom-roles': (): Answer => [
    200,
    [custom('Uploads', ['look', 'build']), custom('Releases', ['look', 'approve'])],
  ],
});
const bodyOf = (request: ReturnType<typeof playEngine>, method: string, path: string) => {
  const call = request.mock.calls.find(([it]) => it.method === method && it.path.endsWith(path));
  return JSON.parse(String(call?.[0].body));
};
const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

it('says how each account is, in words', () => {
  expect(stateOf(account).words).toMatch(/^Works until/);
  expect(stateOf({ ...account, has_ended: true }).words).toMatch(/^Ended on/);
  expect(stateOf({ ...account, stops_at: inDays(3) }).words).toBe('Needs a new owner');
  expect(stateOf({ ...account, is_unused: true }).words).toBe('Nobody uses it');
  expect(stateOf({ ...account, keys: [] }).words).toBe('No key that works');
  expect(stateOf({ ...account, role: null }).words).toBe('Its role is gone');
});

it('adds a service account with a project, a role, an owner and a last day', async () => {
  const request = playEngine({
    ...known([]),
    'POST /service-accounts': () => [201, account],
  });
  open(<ServiceAccountsScreen />);
  await screen.findByText('There is no service account');
  fireEvent.click(screen.getByRole('button', { name: 'Add a service account' }));
  const dialog = await screen.findByRole('dialog', { name: 'Add a service account' });
  await within(dialog).findByRole('option', { name: 'Ana Diaz' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add the service account' }));
  for (const missing of ['Enter a name.', 'Choose the project.', 'Choose a role.']) {
    await within(dialog).findByText(missing);
  }
  await within(dialog).findByText('Choose who answers for it.');
  const roles = within(within(dialog).getByLabelText('Role')).getAllByRole('option');
  // A role that approves is not on the list.
  expect(roles.map((it) => it.textContent)).toEqual([
    'Choose a role',
    'Viewer',
    'Builder',
    'Uploads',
  ]);
  type('Name', ' Night upload ');
  type('Project', CLAIMS);
  type('Role', 'builder');
  type('Owner', ana.id);
  type('Last day', '2199-01-01');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add the service account' }));
  await within(dialog).findByText(/^Choose a day from today to/);
  type('Last day', inDays(30).slice(0, 10));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add the service account' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(bodyOf(request, 'POST', '/service-accounts')).toMatchObject({
    name: 'Night upload',
    project_id: CLAIMS,
    role: 'builder',
    owner_id: ana.id,
  });
});

it('shows a new key once, and says when the old one stops', async () => {
  const request = playEngine({
    ...known([{ ...account, is_mine: true }], nobody),
    [`POST /service-accounts/${account.id}/keys/${key.id}/replace`]: () => [
      201,
      { token: 'nxsa_made-up', key },
    ],
  });
  open(<ServiceAccountsScreen />);
  await screen.findByText('Service accounts for which you answer');
  expect(screen.queryByRole('button', { name: 'Add a service account' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Open Night upload' }));
  expect(screen.queryByRole('button', { name: 'End it now' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Replace the key …w3Xq' }));
  type('The old key goes on for', '31');
  fireEvent.click(screen.getByRole('button', { name: 'Make the new key' }));
  await screen.findByText('Enter a whole number from 0 to 30.');
  type('The old key goes on for', '3');
  fireEvent.click(screen.getByRole('button', { name: 'Make the new key' }));
  await screen.findByText('nxsa_made-up');
  screen.getByText('Copy it now. It is not shown again.');
  expect(bodyOf(request, 'POST', '/replace')).toMatchObject({ old_stops_in_days: 3 });
});

it('a key never ends after its account', async () => {
  const short = { ...account, is_mine: true, ends_at: inDays(20), keys: [] };
  const request = playEngine({
    ...known([short], nobody),
    [`POST /service-accounts/${account.id}/keys`]: () => [201, { token: 'nxsa_made-up', key }],
  });
  open(<ServiceAccountsScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Open Night upload' }));
  fireEvent.click(screen.getByRole('button', { name: 'Make a key' }));
  fireEvent.click(screen.getByRole('button', { name: 'Make the key' }));
  await screen.findByText('nxsa_made-up');
  expect(bodyOf(request, 'POST', '/keys').ends_at).toBe(short.ends_at);
});

it('asks an admin for a new owner when the owner has left', async () => {
  const request = playEngine({
    ...known([{ ...account, stops_at: inDays(9) }]),
    [`PUT /service-accounts/${account.id}`]: () => [200, account],
  });
  open(<ServiceAccountsScreen />);
  await screen.findByText('“Night upload” needs a new owner.');
  screen.getByText(/Its keys stop working on/);
  fireEvent.click(screen.getByRole('button', { name: 'Name a new owner for Night upload' }));
  await screen.findByRole('option', { name: 'Ana Diaz' });
  fireEvent.click(screen.getByRole('button', { name: 'Save the change' }));
  await screen.findByText('Choose who answers for it.');
  type('Owner', ana.id);
  fireEvent.click(screen.getByRole('button', { name: 'Save the change' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(bodyOf(request, 'PUT', account.id)).toMatchObject({ owner_id: ana.id, role: 'builder' });
});

it('takes a key back, and ends an account', async () => {
  const request = playEngine({
    ...known([account]),
    [`DELETE /service-accounts/${account.id}/keys/${key.id}`]: () => [204, null],
    [`POST /service-accounts/${account.id}/end`]: () => [204, null],
  });
  open(<ServiceAccountsScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Open Night upload' }));
  fireEvent.click(screen.getByRole('button', { name: 'Take back the key …w3Xq' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Take it back' }));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  fireEvent.click(await screen.findByRole('button', { name: 'End it now' }));
  const asking = await screen.findByRole('alertdialog');
  fireEvent.click(within(asking).getByRole('button', { name: 'End it now' }));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  const sent = request.mock.calls.map(([it]) => `${it.method} ${it.path.split('/').pop()}`);
  expect(sent).toContain(`DELETE ${key.id}`);
  expect(sent).toContain('POST end');
});
