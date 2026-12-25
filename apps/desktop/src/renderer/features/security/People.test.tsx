import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { PeopleScreen } from './PeopleScreen';
import { type Answer, everything, open, playEngine } from './play-engine';
import { SignInScreen } from './SignInScreen';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const onServer: Answer = [200, { ...everything, people_sign_in: true }];
const PROVIDER = '01900000-0000-7000-8000-00000000000a';
const BEN = '01900000-0000-7000-8000-0000000000b1';
const LISTED = '01900000-0000-7000-8000-0000000000b2';
const CARDS = '01900000-0000-7000-8000-0000000000c1';
const ROLE = '01900000-0000-7000-8000-0000000000d1';

const ben = {
  id: BEN,
  provider_id: PROVIDER,
  name: 'Ben Osei',
  email: 'ben@example.com',
  signed_in_at: '2026-12-24T09:00:00Z',
  listed_id: LISTED,
  waits: false,
  is_shared: false,
};
const people = { people: [ben], there_are_more: false, waiting: [] };
const words = {
  roles: [],
  rights: [
    { id: 'look', title: 'See dashboards' },
    { id: 'build', title: 'Train and compare' },
    { id: 'approve', title: 'Approve models' },
  ],
};
const access = {
  person: ben,
  refusal: null,
  refusal_text: null,
  groups: ['claims-team'],
  groups_at: '2026-12-24T09:00:00Z',
  reasons: [
    {
      group: 'claims-team',
      role: 'builder',
      role_title: 'Builder',
      rights: ['look', 'build'],
      everywhere: false,
      project_ids: [CARDS],
    },
  ],
  rights: [
    { right: 'look', title: 'See dashboards', everywhere: false, project_ids: [CARDS] },
    { right: 'approve', title: 'Approve models', everywhere: false, project_ids: [] },
  ],
  session_count: 1,
};
const role = {
  id: ROLE,
  key: `custom:${ROLE}`,
  title: 'Claims builder',
  rights: ['look', 'build'],
  business_units: ['Claims'],
  data_classes: [],
  regions: ['EU', 'UK'],
  made_by: 'Ana Diaz',
};
const known = {
  'GET /my-rights': () => onServer,
  'GET /people': (): Answer => [200, people],
  'GET /custom-roles': (): Answer => [200, []],
  'GET /roles': (): Answer => [200, words],
};

it('says what a person may do, and because of which group and role', async () => {
  const signOut = `DELETE /people/${BEN}/sessions`;
  const request = playEngine({
    ...known,
    [`GET /people/${BEN}/access`]: () => [200, access],
    [signOut]: () => [204, null],
  });
  open(<PeopleScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Rights of Ben Osei' }));
  const dialog = within(await screen.findByRole('dialog'));
  const why = within(await dialog.findByRole('grid', { name: 'Why: the roles' }));
  why.getByRole('row', { name: /claims-team Builder/ });
  dialog.getByText(/it may be different today/);
  const what = within(dialog.getByRole('grid', { name: 'What they may do' }));
  within(what.getByRole('row', { name: /See dashboards/ })).getByText('Yes');
  within(what.getByRole('row', { name: /Approve models/ })).getByText('No');
  fireEvent.click(dialog.getByRole('button', { name: 'Sign them out everywhere' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([one]) => one.method === 'DELETE')).toBe(true),
  );
});

it('marks an account that several people use', async () => {
  let shared = false;
  playEngine({
    ...known,
    [`GET /people/${BEN}/access`]: () => [
      200,
      { ...access, person: { ...ben, is_shared: shared } },
    ],
    [`PUT /people/${BEN}/shared`]: () => {
      shared = true;
      return [204, null];
    },
  });
  open(<PeopleScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Rights of Ben Osei' }));
  const mark = () => screen.getByRole('checkbox', { name: 'Several people use this account' });
  await waitFor(mark);
  fireEvent.click(mark());
  await waitFor(() => expect((mark() as HTMLInputElement).checked).toBe(true));
});

it('says why somebody cannot come in', async () => {
  const text = 'None of their groups has a role on this server.';
  const refused = { ...access, refusal: 'no_role', refusal_text: text, reasons: [] };
  playEngine({
    ...known,
    [`GET /people/${BEN}/access`]: () => [200, { ...refused, session_count: 0 }],
  });
  open(<PeopleScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'Rights of Ben Osei' }));
  await screen.findByText('They cannot come in.');
  screen.getByText(text);
  const signOut = screen.getByRole('button', { name: 'Sign them out everywhere' });
  expect(signOut.getAttribute('aria-disabled')).toBe('true');
});

it('asks before somebody who was away comes in again', async () => {
  const place = `/identity/providers/${PROVIDER}/people-list/people/${LISTED}/access`;
  const request = playEngine({
    ...known,
    'GET /people': () => [200, { ...people, waiting: [{ ...ben, waits: true }] }],
    [`POST ${place}`]: () => [204, null],
  });
  open(<PeopleScreen />);
  await screen.findByText('Ben Osei was switched off once, and waits to be let in again.');
  fireEvent.click(screen.getByRole('button', { name: 'Let Ben Osei in' }));
  expect(request.mock.calls.some(([one]) => one.method === 'POST')).toBe(false);
  fireEvent.click(await screen.findByRole('button', { name: 'Let them in' }));
  await waitFor(() =>
    expect(request.mock.calls.filter(([one]) => one.method === 'POST')).toHaveLength(1),
  );
});

it('makes a role with limits, and shows what the engine refuses', async () => {
  const sent: unknown[] = [];
  const detail = 'Nobody can make a role that may do more than they may do themselves.';
  playEngine({
    ...known,
    'POST /custom-roles': (body) => {
      sent.push(JSON.parse(body ?? ''));
      const problem = { title: 'Refused', status: 403, code: 'security.right_required' };
      return sent.length === 1
        ? [403, { ...problem, detail, next_step: 'Leave it out.' }]
        : [201, role];
    },
  });
  open(<PeopleScreen />);
  await screen.findByText('No custom role');
  expect(screen.queryByText('Data and region of each project')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Make a role' }));
  const dialog = within(await screen.findByRole('dialog'));
  expect(dialog.queryByLabelText('See dashboards')).toBeNull();
  fireEvent.change(dialog.getByLabelText('Name'), { target: { value: ' Claims builder ' } });
  fireEvent.click(dialog.getByLabelText('Train and compare'));
  const regions = dialog.getByLabelText(/Only these regions/);
  fireEvent.change(regions, { target: { value: 'EU, UK,' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Make the role' }));
  await dialog.findByText(new RegExp(detail));
  expect(sent[0]).toEqual({
    title: 'Claims builder',
    rights: ['look', 'build'],
    business_units: [],
    data_classes: [],
    regions: ['EU', 'UK'],
  });
  fireEvent.click(dialog.getByRole('button', { name: 'Make the role' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
});

it('names the groups that still have a role', async () => {
  const detail = '2 groups have the role “Claims builder”: “cards-team”, “claims-team”.';
  const project = { project_id: CARDS, name: 'Cards', business_unit: 'Payments' };
  playEngine({
    ...known,
    'GET /custom-roles': () => [200, [role]],
    'GET /project-labels': () => [200, [{ ...project, data_class: null, region: 'EU' }]],
    [`DELETE /custom-roles/${ROLE}`]: () => [
      409,
      { title: 'In use', status: 409, code: 'x', detail, next_step: 'Take it away first.' },
    ],
  });
  open(<PeopleScreen />);
  await screen.findByText('Business unit: Claims. Region: EU or UK');
  await screen.findByRole('row', { name: /Cards Payments Not set EU/ });
  fireEvent.click(screen.getByRole('button', { name: 'Remove “Claims builder”' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Remove the role' }));
  await screen.findByText(/2 groups have the role/);
});

// -- the list that a login service sends --------------------------------------------------------- //

const settings = (people_list: unknown) => ({
  address: 'https://nx.example.com',
  answer_addresses: [],
  limits: { longest_minutes: 480, idle_minutes: 60 },
  setup_is_open: false,
  providers: [
    {
      id: PROVIDER,
      kind: 'oidc',
      name: 'Made-up login',
      address: 'https://login.example.com',
      client_id: 'nx',
      groups_from: 'groups',
      certificates: [],
      ends_soon_at: null,
      people_list,
    },
  ],
  role_rules: [],
});

it('shows the token of a people list once', async () => {
  const place = `/identity/providers/${PROVIDER}/people-list`;
  const made = {
    address: 'https://nx.example.com/api/v1/security/scim/v2',
    token: 'made-up-token',
  };
  let list: unknown = null;
  playEngine({
    ...known,
    'GET /identity': () => [200, settings(list)],
    [`POST ${place}/token`]: () => {
      list = {
        decides: false,
        token_made_at: '2026-12-25T10:00:00Z',
        heard_at: null,
        people: 0,
        groups: 0,
      };
      return [201, made];
    },
  });
  open(<SignInScreen />);
  fireEvent.click(await screen.findByRole('button', { name: 'People list' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Make a token' }));
  await screen.findByText(/made-up-token/);
  screen.getByText('Copy the token now. It is not shown again.');
  // Nobody can be locked out by an empty list.
  const decide = await screen.findByRole('button', { name: 'Let the list decide' });
  expect(decide.getAttribute('aria-disabled')).toBe('true');
});

it('asks before the list decides who gets in', async () => {
  const sent: unknown[] = [];
  const list = {
    decides: false,
    token_made_at: '2026-12-25T10:00:00Z',
    heard_at: '2026-12-25T11:00:00Z',
    people: 41,
    groups: 3,
  };
  playEngine({
    ...known,
    'GET /identity': () => [200, settings(list)],
    [`PUT /identity/providers/${PROVIDER}/people-list`]: (body) => {
      sent.push(JSON.parse(body ?? ''));
      return [204, null];
    },
  });
  open(<SignInScreen />);
  await screen.findByText('Each sign-in says it. 41 people in its list');
  fireEvent.click(screen.getByRole('button', { name: 'People list' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Let the list decide' }));
  const asked = within(await screen.findByRole('alertdialog'));
  asked.getByText(/Everybody else is signed out with their next click/);
  expect(sent).toHaveLength(0);
  fireEvent.click(asked.getByRole('button', { name: 'Let the list decide' }));
  await waitFor(() => expect(sent).toEqual([{ decides: true }]));
});
