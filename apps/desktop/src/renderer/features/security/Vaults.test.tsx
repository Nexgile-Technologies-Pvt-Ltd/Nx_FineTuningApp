import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { type Answer, open, playEngine } from './play-engine';
import { VaultsCard } from './Vaults';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name, address and password in this file is made up.
const ID = '01900000-0000-7000-8000-0000000000f1';
const login = {
  way: 'credential',
  begins_with: 'claims/',
  test_path: 'claims/crm#password',
  address: 'https://vault.example.com:8200',
  internal: false,
  client_id: 'made-up-role',
  namespace: '',
  mount: 'secret',
  version: 2,
  login_path: 'approle',
  role: '',
  tenant: '',
  region: '',
  google_project: '',
};
const vault = {
  id: ID,
  name: 'claims',
  kind: 'hashicorp',
  project_id: null,
  login,
  example: 'vault:claims/claims/crm#password',
  used_by: ['Password of the CRM'],
  added_at: '2026-12-24T09:00:00Z',
  answered_at: '2026-12-25T09:00:00Z',
  failing_since: null,
  problem: null,
  next_step: null,
};
const refused = (status: number, detail: string, next_step: string | null = null): Answer => [
  status,
  { title: 'The vault says no', status, code: 'security.vault_refused', detail, next_step },
];
const type = (form: ReturnType<typeof within>, label: string, value: string) =>
  fireEvent.change(form.getByLabelText(label, { exact: false }), { target: { value } });

it('adds a vault, and says why it does not work', async () => {
  const sent: unknown[] = [];
  let added = false;
  const onChanged = vi.fn();
  playEngine({
    'GET /vaults': () => [200, added ? [vault] : []],
    'POST /vaults': (body) => {
      sent.push(JSON.parse(body ?? ''));
      if (sent.length === 1) return refused(403, 'The vault does not accept the login.');
      added = true;
      return [201, vault];
    },
  });
  open(<VaultsCard onChanged={onChanged} />);
  await screen.findByText('No vault yet');
  fireEvent.click(screen.getByRole('button', { name: 'Add a vault' }));
  const form = within(await screen.findByRole('dialog'));
  const save = form.getByRole('button', { name: 'Test and add' });
  fireEvent.click(save);
  await form.findByText('Fill in “Address”.');
  form.getByText('Fill in “Role ID”.');
  form.getByText('The app needs this to log in.');
  form.getByText('Enter a secret that the app may read.');
  form.getByText('Use up to 40 small letters, digits and “-”.');
  expect(sent).toEqual([]);

  fireEvent.change(form.getByRole('textbox', { name: 'Name' }), { target: { value: 'claims' } });
  type(form, 'Address', login.address);
  type(form, 'Role ID', 'made-up-role');
  type(form, 'Secret ID', 'made-up-secret');
  type(form, 'Only what begins with', 'claims');
  type(form, 'A secret to test with', login.test_path);
  fireEvent.click(save);
  await form.findByText('The vault does not accept the login.');
  fireEvent.click(save);
  await screen.findByRole('row', { name: /claims HashiCorp .* Every project .* Works 1 password/ });
  expect(onChanged).toHaveBeenCalledOnce();
  expect(sent[1]).toEqual({
    name: 'claims',
    kind: 'hashicorp',
    project_id: null,
    login: { ...login, begins_with: 'claims', login_path: '' },
    credential: 'made-up-secret',
  });
});

it('asks each kind of vault only for what it needs', async () => {
  playEngine({ 'GET /vaults': () => [200, []] });
  open(<VaultsCard onChanged={() => {}} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a vault' }));
  const form = within(await screen.findByRole('dialog'));
  const labels = () =>
    form.getAllByRole('textbox').map((it) => (it as HTMLInputElement).labels?.[0]?.textContent);
  form.getByRole('radio', { name: 'With a token' });
  type(form, 'Kind', 'google');
  expect(form.queryByRole('radio', { name: 'With a token' })).toBeNull();
  expect(form.queryByLabelText('It is inside your network')).toBeNull();
  form.getByLabelText('The JSON file of the key, as text');
  fireEvent.click(form.getByRole('radio', { name: 'Google Cloud says who the app is' }));
  expect(form.queryByLabelText('The JSON file of the key, as text')).toBeNull();
  expect(labels().join(' ')).toContain('Project ID in Google Cloud');
  type(form, 'Kind', 'azure');
  fireEvent.click(form.getByRole('radio', { name: 'With an app registration' }));
  form.getByLabelText('Directory (tenant) ID');
  form.getByLabelText('Client secret');
});

it('names every address before the vault is saved', async () => {
  const asked: unknown[] = [];
  playEngine({
    'GET /vaults': () => [200, []],
    'POST /vaults/hosts': (body) => {
      const place = JSON.parse(body ?? '');
      asked.push(place);
      const known = place.region === 'eu-central-1';
      return [200, { hosts: known ? ['secrets.example.com', 'login.example.com'] : [] }];
    },
  });
  open(<VaultsCard onChanged={() => {}} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a vault' }));
  const form = within(await screen.findByRole('dialog'));
  type(form, 'Address', 'https://typed.example.com');
  type(form, 'Kind', 'google');
  type(form, 'Kind', 'aws');
  expect(form.queryByText(/may then connect to/)).toBeNull();
  type(form, 'Region', 'eu-central-1');
  await form.findByText('The app may then connect to secrets.example.com and login.example.com.');
  expect(asked).toContainEqual({ kind: 'google', way: 'credential', address: '', region: '' });
});

it('changes a vault without asking for the login again', async () => {
  const sent: unknown[] = [];
  playEngine({
    'GET /vaults': () => [200, [vault]],
    [`PUT /vaults/${ID}`]: (body) => {
      sent.push(JSON.parse(body ?? ''));
      return [200, vault];
    },
  });
  open(<VaultsCard onChanged={() => {}} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Change claims' }));
  const form = within(await screen.findByRole('dialog'));
  expect(form.queryByLabelText('Kind')).toBeNull();
  type(form, 'Only what begins with', 'claims/live');
  fireEvent.click(form.getByRole('button', { name: 'Test and save' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(sent).toEqual([{ login: { ...login, begins_with: 'claims/live' }, credential: null }]);
});

it('shows a vault that does not work, tests it, and does not remove it while it is in use', async () => {
  let works = false;
  const down = {
    ...vault,
    failing_since: '2026-12-25T10:00:00Z',
    problem: 'The vault “claims” did not answer in time.',
    next_step: 'Try again in a few minutes.',
  };
  playEngine({
    'GET /vaults': () => [200, [works ? vault : down]],
    [`POST /vaults/${ID}/test`]: () => {
      if (!works) {
        works = true;
        return refused(503, 'It is still down.');
      }
      return [200, vault];
    },
    [`DELETE /vaults/${ID}`]: () =>
      refused(409, 'Passwords still come from this vault, for example “Password of the CRM”.'),
  });
  open(<VaultsCard onChanged={() => {}} />);
  await screen.findByText(/“claims” does not work\. The vault “claims” did not answer in time/);
  fireEvent.click(screen.getByRole('button', { name: 'Test claims' }));
  await screen.findByText('It is still down.');
  fireEvent.click(
    within(screen.getByRole('dialog')).getAllByRole('button', { name: /close/i })[0] as HTMLElement,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Test claims' }));
  await screen.findByRole('dialog', { name: 'The vault works' });
  await screen.findByRole('row', { name: /Works/ });
  fireEvent.click(
    within(screen.getByRole('dialog')).getAllByRole('button', { name: /close/i })[0] as HTMLElement,
  );

  fireEvent.click(screen.getByRole('button', { name: 'Remove claims' }));
  const sure = within(await screen.findByRole('alertdialog'));
  fireEvent.click(sure.getByRole('button', { name: 'Remove' }));
  await sure.findByText(/Password of the CRM/);
});
