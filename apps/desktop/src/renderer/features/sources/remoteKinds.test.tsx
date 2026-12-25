import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PlaceScreen } from './PlaceScreen';
import { RemoteForm } from './RemoteForm';
import { SourceScreen } from './SourceScreen';
import { SourcesScreen } from './SourcesScreen';
import { placeOf, REMOTE_KINDS, type RemoteKind, remoteKind } from './remote';
import { list, play, onlyTheProject } from './testing';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const SOURCE = '01900000-0000-7000-8000-000000000001';
const HERE = `/connections/${SOURCE}`;
const KEY = '{\n  "type": "service_account",\n  "private_key": "made-up"\n}';

const sourceOf = (kind: string, kind_label: string, settings: Record<string, unknown>) => ({
  id: SOURCE,
  project_id: PROJECT,
  name: 'Claims',
  kind,
  kind_label,
  is_local: false,
  addresses: [{ name: 'a', host: 'a', port: 443, is_internal: false, is_allowed: true }],
  settings,
  rules: { include: [], exclude: [], media_types: [] },
  reading: { languages: ['en'] },
  schedule: { every: 'never' as const, at: '02:00', weekday: 0 },
  next_sync_at: null,
  question: null,
  created_at: '2026-12-25T08:00:00Z',
  updated_at: '2026-12-25T08:00:00Z',
  documents_by_state: {},
  held: 0,
  last_sync: null,
  sync_now: null,
});

const drive = sourceOf('google_drive', 'Google Drive', { sign_in: 'key', drive: '', place: '' });
const share = sourceOf('smb', 'File share', {
  at: 'inside',
  address: '\\\\files\\claims',
  folder: '',
  user: 'COMPANY\\reader',
  place: '',
});

function open(first: 'sources' | 'place' | 'source') {
  const props = { params: { sourceId: SOURCE }, query: new URLSearchParams(), projectId: PROJECT };
  render(
    <MemoryRouter initialEntries={[`/${first}`]}>
      <Routes>
        <Route path="/sources" element={<SourcesScreen {...props} params={{}} />} />
        <Route path="/place" element={<PlaceScreen {...props} />} />
        <Route path="/source" element={<SourceScreen {...props} />} />
        <Route path="/sources/connections/:id/place" element={<p>Choose the place now</p>} />
        <Route path="/sources/connections/:id/scope" element={<p>The files of the source</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));

/** The form for a new source of this kind, and what it sends. */
async function connect(label: string, saved: object) {
  const { calls } = play({
    'GET /languages': () => [200, []],
    'GET /connections': () => [200, list()],
    'POST /connections': () => [201, saved],
  });
  open('sources');
  await screen.findByText('No sources yet');
  fireEvent.click(screen.getAllByRole('button', { name: 'Connect a source' })[0] as HTMLElement);
  fireEvent.click(screen.getByLabelText(label));
  return () => calls.find(({ call }) => call === 'POST /connections')?.body;
}

beforeEach(() => {
  // jsdom has no dialogs yet.
  HTMLDialogElement.prototype.showModal ??= function show(this: HTMLDialogElement) {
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

describe('Google', () => {
  it('takes the whole key file, keeps it hidden, and asks for the place next', async () => {
    const sent = await connect('In Google Drive', drive);
    const field = screen.getByLabelText('Key file') as HTMLInputElement;
    expect(field.type).toBe('password');
    type('Name', 'Claims');
    type('Key file', 'nx-reader@made-up.iam.gserviceaccount.com');
    fireEvent.click(
      screen.getByLabelText('Let the app connect to www.googleapis.com, oauth2.googleapis.com'),
    );
    press('Connect');
    await screen.findByText(/Paste the whole text of the key file/);
    type('Key file', KEY);
    press('Connect');
    await screen.findByText('Choose the place now');
    const body = sent() as { settings: object; secrets: Record<string, string> };
    expect(body).toMatchObject({
      kind: 'google_drive',
      settings: { sign_in: 'key' },
      allow_addresses: ['www.googleapis.com', 'oauth2.googleapis.com'],
    });
    expect(JSON.parse(body.secrets['key_file'] ?? '')).toMatchObject({ type: 'service_account' });
    expect(JSON.stringify(body.settings)).not.toContain('made-up');
  });

  it('goes straight to the files when the bucket is known and nobody signs in', async () => {
    const settings = { sign_in: 'key', bucket: 'claims-documents', prefix: '' };
    const sent = await connect(
      'In Google Cloud Storage',
      sourceOf('google_storage', 'Google Cloud Storage', settings),
    );
    expect(screen.queryByLabelText(/^Project ID/)).toBeNull();
    type('Name', 'Claims');
    type('Key file', KEY);
    type(/^Bucket/, 'gs://claims-documents');
    onlyTheProject();
    fireEvent.click(screen.getByLabelText(/^Let the app connect to storage\.googleapis\.com/));
    press('Connect');
    await screen.findByText(/without “gs:\/\/” and without a path/);
    type(/^Bucket/, 'claims-documents');
    press('Connect');
    await screen.findByText('The files of the source');
    expect(sent()).toMatchObject({ settings: { bucket: 'claims-documents' } });
  });

  it('lets a person sign in with Google, and names the drives', async () => {
    const mine = { ...drive, settings: { ...drive.settings, sign_in: 'user' } };
    const settings = { drive: '', folder: 'root' };
    play({
      [`GET ${HERE}`]: () => [200, mine],
      [`GET ${HERE}/sign-in`]: () => [200, { state: 'signed_in', account: 'sample@a.example' }],
      [`GET ${HERE}/places`]: () => [
        200,
        [{ id: 'drive//root', kind: 'drive', name: 'My Drive', settings }],
      ],
    });
    open('place');
    await screen.findByText('Signed in as sample@a.example.');
    expect(screen.getByRole('heading', { name: 'Google account' })).toBeTruthy();
    expect(await screen.findByRole('button', { name: 'Read “My Drive”' })).toBeTruthy();
    expect(screen.getByText('Drive')).toBeTruthy();
  });
});

describe('Confluence', () => {
  it('asks a cloud and an own server for different things', async () => {
    const at = { at: 'cloud', address: 'https://company.atlassian.net', space: '', place: '' };
    const sent = await connect('In Confluence', sourceOf('confluence', 'Confluence', at));
    expect(screen.getByLabelText('Email address')).toBeTruthy();
    type('Address', 'https://wiki.company.example');
    type('Email address', 'nx-reader@company.example');
    type('API token', 'made-up');
    type('Name', 'Claims');
    fireEvent.click(screen.getByLabelText(/^Let the app connect to your Confluence, api\.atl/));
    press('Connect');
    await screen.findByText(/Enter the address of your site/);
    type('Address', 'company.atlassian.net/wiki/home');
    press('Connect');
    await screen.findByText('Choose the place now');
    expect(sent()).toMatchObject({
      settings: { at: 'cloud', token_has_scopes: 'true', email: 'nx-reader@company.example' },
      secrets: { token: 'made-up' },
      allow_addresses: ['company.atlassian.net', 'api.atlassian.com', 'api.media.atlassian.com'],
    });

    cleanup();
    await connect('In Confluence', sourceOf('confluence', 'Confluence', at));
    fireEvent.click(screen.getByLabelText('On a server in our own network'));
    expect(screen.queryByLabelText('Email address')).toBeNull();
    expect(screen.queryByText('What may this token do?')).toBeNull();
    type('Personal access token', 'made-up');
    type('Address', 'https://company.atlassian.net');
    press('Connect');
    await screen.findByText(/in the cloud of Atlassian. Choose that above/);
  });

  it('offers spaces, which are read as a whole', async () => {
    const wiki = sourceOf('confluence', 'Confluence', { at: 'cloud', space: '', place: '' });
    const { calls } = play({
      [`GET ${HERE}`]: () => [200, wiki],
      [`GET ${HERE}/places`]: () => [
        200,
        [{ id: 'CLAIMS', kind: 'space', name: 'Claims (CLAIMS)', settings: { space: 'CLAIMS' } }],
      ],
      [`PATCH ${HERE}`]: () => [200, wiki],
    });
    open('place');
    fireEvent.click(await screen.findByRole('button', { name: 'Read “Claims (CLAIMS)”' }));
    expect(screen.queryByRole('button', { name: /^Open/ })).toBeNull();
    await screen.findByText('The files of the source');
    expect(calls.find(({ call }) => call.startsWith('PATCH'))?.body).toMatchObject({
      settings: { space: 'CLAIMS', place: 'Claims (CLAIMS)' },
    });
  });
});

describe('a file share', () => {
  it('is one of the places that a person can choose', async () => {
    await connect('In a file share that is not connected on this computer', share);
    expect(screen.getByLabelText('Address of the share')).toBeTruthy();
  });

  it('is connected with a user and a password, and shows where it is', async () => {
    const { calls } = play({
      'GET /languages': () => [200, []],
      'POST /connections': () => [201, share],
    });
    const onSaved = vi.fn();
    const form = { projectId: PROJECT, onSaved, onCancel: vi.fn() };
    render(<RemoteForm kind={remoteKind('smb') as RemoteKind} {...form} />);
    type('Address of the share', 'files');
    type('User', 'COMPANY\\reader');
    type('Password', 'made-up');
    type(/^Folder in the share/, '..\\other');
    type('Name', 'Claims');
    onlyTheProject();
    fireEvent.click(screen.getByLabelText('Let the app connect to your file server'));
    press('Connect');
    await screen.findByText(/Enter the server and the share/);
    expect(screen.getByText('Enter a folder without “.” and “..”.')).toBeTruthy();
    type('Address of the share', '\\\\files\\claims');
    type(/^Folder in the share/, '');
    press('Connect');
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
    expect(calls.find(({ call }) => call.startsWith('POST'))?.body).toMatchObject({
      kind: 'smb',
      settings: { at: 'inside', address: '\\\\files\\claims', user: 'COMPANY\\reader' },
      secrets: { password: 'made-up' },
      allow_addresses: ['files:445'],
    });
    const { settings } = share;
    expect(placeOf(share as never)).toBe('\\\\files\\claims');
    expect(placeOf({ ...share, settings: { ...settings, folder: '2026' } } as never)).toBe(
      '\\\\files\\claims, 2026',
    );
  });

  it('keeps the password that is there when nothing else is typed', async () => {
    const { calls } = play({
      'GET /languages': () => [200, []],
      [`GET ${HERE}`]: () => [200, share],
      [`PATCH ${HERE}`]: () => [200, share],
    });
    open('source');
    fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
    type(/^Folder in the share/, 'contracts');
    fireEvent.click(screen.getByLabelText('Let the app connect to files:445'));
    fireEvent.click(screen.getByLabelText('Let the app connect to files:445'));
    press('Save changes');
    await vi.waitFor(() => expect(calls.some(({ call }) => call.startsWith('PATCH'))).toBe(true));
    expect(calls.find(({ call }) => call.startsWith('PATCH'))?.body).toMatchObject({
      settings: { folder: 'contracts' },
      secrets: {},
    });
  });
});

const NAMED: Array<[kind: string, values: Record<string, string>, addresses: string[]]> = [
  [
    'confluence',
    { at: 'cloud', address: 'https://Company.atlassian.net/wiki', token_has_scopes: 'false' },
    ['company.atlassian.net', 'api.media.atlassian.com'],
  ],
  ['confluence', { at: 'inside', address: 'http://wiki.example/c' }, ['wiki.example:80']],
  ['confluence', { at: 'inside', address: 'wiki.example:8443' }, ['wiki.example:8443']],
  [
    'confluence',
    { at: 'internet', address: 'https://user:secret@wiki.example' },
    ['your Confluence'],
  ],
  ['smb', { address: '//Files.example/claims/2026' }, ['files.example:445']],
  ['smb', { address: 'smb://files.example:4450/claims' }, ['files.example:4450']],
  ['smb', { address: '\\\\[fd00::1]\\claims' }, ['fd00::1:445']],
  ['smb', { address: '\\\\files' }, ['your file server']],
  ['smb', { address: 'https://files.example/claims' }, ['your file server']],
];

it.each(NAMED)('names the same addresses as the engine: %s %o', (kind, values, addresses) => {
  expect(remoteKind(kind)?.addresses(values)).toEqual(addresses);
});

it('has a form for each kind of source on another computer', () => {
  expect(REMOTE_KINDS.map(({ kind }) => kind).toSorted()).toEqual([
    'azure_blob',
    'confluence',
    'google_drive',
    'google_storage',
    's3',
    'sharepoint',
    'smb',
  ]);
});
