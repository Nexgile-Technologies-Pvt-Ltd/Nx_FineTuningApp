import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { ProtectionScreen } from './ProtectionScreen';
import { type Answer, everything, open, playEngine } from './play-engine';

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and address in this file is made up.
const AT = '2026-12-25T09:00:00Z';
const key = {
  state: 'works',
  kind: 'AWS KMS',
  name: 'aws:arn:aws:kms:eu-central-1:111122223333:key/made-up',
  last_yes_at: AT,
  asked_at: AT,
  locks_at: null,
  locked_at: null,
  problem: null,
  next_step: null,
  not_changed: null,
  asks_every_seconds: 60,
  goes_on_seconds: 600,
};
const locks = [
  { name: key.name, since: '2026-12-24T09:00:00Z', until: null },
  {
    name: 'encryption-key (0123456789abcdef)',
    since: '2026-11-01T09:00:00Z',
    until: '2026-12-24T09:00:00Z',
  },
];
const parts = [
  { id: 'server', title: 'This server', address: 'nx', region: null, is_known: false },
  {
    id: 'storage',
    title: 'The storage',
    address: 's3.eu-central-1.amazonaws.com',
    region: 'eu-central-1',
    is_known: true,
  },
];
const gpu = {
  rule_id: '01900000-0000-7000-8000-0000000000f1',
  purpose: 'training_server',
  host: 'gpu1.corp.example',
  port: 22,
  note: '',
  region: null as string | null,
  is_known: false,
  managed: false,
};
const now = { is_encrypted: true, key: null, keys: [], regions: [], parts, places: [] };
const known = {
  'GET /my-rights': (): Answer => [200, { ...everything, on_team_server: true }],
};
const refused = (detail: string): Answer => [
  422,
  {
    title: 'Not possible',
    status: 422,
    code: 'security.region_not_valid',
    detail,
    next_step: null,
  },
];

it('shows the key, asks for it, and locks it again', async () => {
  let shown: object = {
    ...key,
    state: 'no_answer',
    problem: 'The key service (AWS KMS) did not answer.',
    next_step: 'Check whether it can be reached.',
    locks_at: '2026-12-25T09:10:00Z',
  };
  const asked: string[] = [];
  playEngine({
    ...known,
    'GET /protection': () => [200, { ...now, key: shown, keys: locks }],
    'POST /protection/key/ask': () => {
      asked.push('ask');
      shown = key;
      return [200, key];
    },
    'POST /protection/key/lock-again': () => {
      asked.push('lock');
      return [200, { seconds: 0.04, name: key.name }];
    },
  });
  open(<ProtectionScreen />);
  await screen.findByText('The key service (AWS KMS) did not answer.');
  expect(screen.getByText(/the server locks its data at/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Ask now' }));
  await screen.findByText('Works');
  expect(screen.queryByText('The key service (AWS KMS) did not answer.')).toBeNull();
  const history = screen.getByRole('grid', { name: 'Keys of this server until today' });
  expect(within(history).getAllByRole('row')).toHaveLength(3);
  fireEvent.click(screen.getByRole('button', { name: 'Lock it with the newest version' }));
  await screen.findByText('The key is locked again. Nothing had to stop.');
  expect(asked).toEqual(['ask', 'lock']);
});

it('says since when the data is locked, and offers no new lock', async () => {
  playEngine({
    ...known,
    'GET /protection': () => [
      200,
      { ...now, key: { ...key, state: 'locked', problem: 'It said no.', locked_at: AT } },
    ],
  });
  open(<ProtectionScreen />);
  await screen.findByText('It said no.');
  expect(screen.getByText('Locked since')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Lock it with the newest version' })).toBeNull();
});

it('keeps the data in a region, and asks where the server is', async () => {
  const sent: unknown[] = [];
  let state: object = now;
  playEngine({
    ...known,
    'GET /protection': () => [200, state],
    'PUT /protection/regions': (body) => {
      sent.push(JSON.parse(body ?? ''));
      if (sent.length === 1) return refused('The storage is in eu-central-1.');
      state = { ...now, regions: ['eu-central-1', 'berlin'], places: [gpu] };
      return [200, state];
    },
  });
  open(<ProtectionScreen />);
  await screen.findByText(/No region is chosen/);
  fireEvent.click(screen.getByRole('button', { name: 'Change the regions' }));
  const form = within(await screen.findByRole('dialog'));
  expect(form.queryByLabelText(/The storage/)).toBeNull();
  fireEvent.change(form.getByLabelText('Regions'), { target: { value: 'EU-Central-1, berlin' } });
  fireEvent.click(form.getByRole('button', { name: 'Save' }));
  await form.findByText('Enter the region.');
  const server = form.getByLabelText('This server: which region?');
  fireEvent.change(server, { target: { value: 'paris' } });
  fireEvent.click(form.getByRole('button', { name: 'Save' }));
  await form.findByText('This is not one of the regions above.');
  expect(sent).toEqual([]);
  fireEvent.change(server, { target: { value: 'berlin' } });
  fireEvent.click(form.getByRole('button', { name: 'Save' }));
  await form.findByText('The storage is in eu-central-1.');
  fireEvent.click(form.getByRole('button', { name: 'Save' }));
  await screen.findByText('eu-central-1, berlin');
  expect(sent[1]).toEqual({ regions: ['eu-central-1', 'berlin'], parts: { server: 'berlin' } });
});

it('refuses an address until somebody says where it is', async () => {
  let place = gpu;
  playEngine({
    ...known,
    'GET /protection': () => [200, { ...now, regions: ['berlin'], places: [place] }],
    [`PUT /protection/places/${gpu.rule_id}`]: (body) => {
      place = { ...gpu, region: JSON.parse(body ?? '').region };
      return [200, now];
    },
  });
  open(<ProtectionScreen />);
  await screen.findByRole('row', { name: /gpu1\.corp\.example:22 .* Not known Refused/ });
  fireEvent.click(screen.getByRole('button', { name: 'Say where it is: gpu1.corp.example' }));
  const form = within(await screen.findByRole('dialog'));
  fireEvent.change(form.getByLabelText('Region'), { target: { value: 'berlin' } });
  fireEvent.click(form.getByRole('button', { name: 'Save' }));
  await screen.findByRole('row', { name: /gpu1\.corp\.example:22 .* berlin Allowed/ });
});

it('shows which connections are not encrypted', async () => {
  playEngine({
    ...known,
    'GET /protection': () => [200, now],
    'POST /protection/scan': () => [
      200,
      [
        { title: 'The database', address: 'db:5432', state: 'plain', says: '2 of 2 are not.' },
        { title: 'The storage', address: 's3:443', state: 'encrypted', says: 'TLSv1.3' },
      ],
    ],
  });
  open(<ProtectionScreen />);
  await screen.findByText(/The key lies in the secret of this server/);
  fireEvent.click(screen.getByRole('button', { name: 'Look now' }));
  await screen.findByRole('row', { name: /The database .* Not encrypted/ });
  await waitFor(() => expect(screen.getAllByRole('row')).toHaveLength(3 + 3));
});

it('has no tab in the desktop app', async () => {
  playEngine({ 'GET /protection': () => [200, now] });
  open(<ProtectionScreen />);
  await screen.findByRole('tab', { name: 'Keys and regions' });
  cleanup();
  const { LogExportScreen } = await import('./LogExportScreen');
  playEngine({});
  open(<LogExportScreen />);
  await screen.findByRole('tab', { name: 'Health' });
  expect(screen.queryByRole('tab', { name: 'Keys and regions' })).toBeNull();
});
