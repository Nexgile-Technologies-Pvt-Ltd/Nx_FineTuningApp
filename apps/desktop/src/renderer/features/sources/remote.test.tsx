import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import { PlaceScreen } from './PlaceScreen';
import { SourceScreen } from './SourceScreen';
import { SourcesScreen } from './SourcesScreen';
import { azureBlob, s3 } from './remote';
import { list, play, onlyTheProject } from './testing';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const SOURCE = '01900000-0000-7000-8000-000000000001';
const HERE = `/connections/${SOURCE}`;
const CLIENT = '0a1b2c3d-0000-4000-8000-00000000000c';
const SITE = 'https://contoso.sharepoint.com/sites/Claims';

const allowed = (is_allowed: boolean) =>
  ['contoso.sharepoint.com', 'graph.microsoft.com', 'login.microsoftonline.com'].map((host) => ({
    name: host,
    host,
    port: 443,
    is_internal: false,
    is_allowed,
  }));

const source = {
  id: SOURCE,
  project_id: PROJECT,
  name: 'Claims',
  kind: 'sharepoint',
  kind_label: 'SharePoint',
  is_local: false,
  addresses: allowed(true),
  settings: {
    site: SITE,
    tenant: 'contoso.onmicrosoft.com',
    client_id: CLIENT,
    sign_in: 'app',
    library: null,
    folder: null,
    place: '',
  } as Record<string, unknown>,
  rules: { include: [], exclude: [], media_types: [] },
  reading: { languages: ['en'] },
  schedule: { every: 'never', at: '02:00', weekday: 0 },
  next_sync_at: null,
  question: null,
  created_at: '2026-12-25T08:00:00Z',
  updated_at: '2026-12-25T08:00:00Z',
  documents_by_state: {},
  held: 0,
  last_sync: null,
  sync_now: null,
};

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
  vi.useRealTimers();
  window.nx = undefined;
});

it('connects SharePoint only after the user allowed the addresses it names', async () => {
  const { calls } = play({
    'GET /languages': () => [200, [{ code: 'en', name: 'English' }]],
    'GET /connections': () => [200, list()],
    'POST /connections': () => [201, source],
  });
  open('sources');
  await screen.findByText('No sources yet');
  fireEvent.click(screen.getAllByRole('button', { name: 'Connect a source' })[0] as HTMLElement);
  fireEvent.click(screen.getByLabelText('In SharePoint'));
  expect(screen.getByLabelText(/Let the app connect to your SharePoint site, graph/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
  await screen.findByText(/Enter the address of a SharePoint site/);
  expect(screen.getByText('Without this, the app cannot reach the source.')).toBeTruthy();
  expect(screen.getByText('Enter the client secret.')).toBeTruthy();

  type('Address of the site', SITE);
  type('Tenant ID', 'contoso.onmicrosoft.com');
  type('Client ID', CLIENT);
  type('Client secret', 'made-up');
  type('Name', 'Claims');
  fireEvent.click(
    screen.getByLabelText(
      'Let the app connect to contoso.sharepoint.com, graph.microsoft.com, login.microsoftonline.com',
    ),
  );
  expect(calls.some(({ call }) => call.startsWith('POST'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
  await screen.findByText('Choose the place now');
  expect(calls.find(({ call }) => call === 'POST /connections')?.body).toMatchObject({
    kind: 'sharepoint',
    settings: { site: SITE, client_id: CLIENT, sign_in: 'app' },
    secrets: { client_secret: 'made-up' },
    allow_addresses: ['contoso.sharepoint.com', 'graph.microsoft.com', 'login.microsoftonline.com'],
    session_only: false,
  });
});

it('never sends a secret that is not asked for', async () => {
  const { calls } = play({
    'GET /languages': () => [200, []],
    [`GET ${HERE}`]: () => [200, source],
    [`PATCH ${HERE}`]: () => [200, source],
  });
  open('source');
  fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
  expect(screen.getByText(/Leave it empty to keep the one that is there/)).toBeTruthy();
  type(/Client secret/, 'typed, then not needed');
  fireEvent.click(screen.getByLabelText('I do, with my Microsoft account'));
  expect(screen.queryByLabelText(/Client secret/)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
  await vi.waitFor(() => expect(calls.some(({ call }) => call.startsWith('PATCH'))).toBe(true));
  const change = calls.find(({ call }) => call.startsWith('PATCH'))?.body as typeof source;
  expect(change).toMatchObject({ secrets: {}, settings: { sign_in: 'user' } });
  // The place that was chosen earlier is not in the form, so it is not sent and stays.
  expect(change.settings).not.toHaveProperty('library');
});

const places: Record<string, unknown[]> = {
  '': [{ id: 'site/1', kind: 'site', name: `Claims (${SITE})`, settings: null }],
  'site/1': [
    {
      id: 'library/d1',
      kind: 'library',
      name: 'Documents',
      settings: { library: 'd1', folder: null },
    },
  ],
  'library/d1': [
    {
      id: 'folder/d1/f1',
      kind: 'folder',
      name: 'Final',
      settings: { library: 'd1', folder: 'f1' },
    },
  ],
  'folder/d1/f1': [],
};

it('goes from the site to the library to the folder', async () => {
  const { calls } = play({
    [`GET ${HERE}`]: () => [200, source],
    [`GET ${HERE}/places`]: (url) => [200, places[url.searchParams.get('inside') ?? '']],
    [`PATCH ${HERE}`]: () => [200, source],
  });
  open('place');
  fireEvent.click(await screen.findByRole('button', { name: /Open “Claims/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Open “Documents”' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Open “Final”' }));
  await screen.findByText('There is no folder in here');
  fireEvent.click(screen.getByRole('button', { name: 'Read all of “Final”' }));
  await screen.findByText('The files of the source');
  expect(calls.find(({ call }) => call.startsWith('PATCH'))?.body).toMatchObject({
    settings: { library: 'd1', folder: 'f1', place: 'Documents / Final' },
  });
});

it('says what to ask the administrator for', async () => {
  play({
    [`GET ${HERE}`]: () => [200, source],
    [`GET ${HERE}/places`]: () => [
      409,
      {
        title: 'Conflict',
        code: 'sources.not_allowed',
        detail: 'Your administrator has not allowed the app to read this site.',
        next_step: 'Ask for “Sites.Selected” and the role “read”.',
      },
    ],
  });
  open('place');
  await screen.findByText(/has not allowed the app to read this site/);
  expect(screen.getByText(/Ask for “Sites.Selected” and the role “read”/)).toBeTruthy();
});

it('signs in in the browser of the user, and goes on by itself', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let now: object = { state: 'not_signed_in', account: null, address: null };
  const address = 'https://login.microsoftonline.com/made-up';
  const { bridge } = play({
    [`GET ${HERE}`]: () => [200, { ...source, settings: { ...source.settings, sign_in: 'user' } }],
    [`GET ${HERE}/sign-in`]: () => [200, now],
    [`POST ${HERE}/sign-in`]: () => {
      now = { state: 'waiting', account: null, address };
      return [201, now];
    },
    [`GET ${HERE}/places`]: () => [200, places['']],
  });
  const openLink = vi.fn(async () => ({ opened: true }));
  bridge.app = { openLink } as unknown as NxBridge['app'];
  open('place');
  fireEvent.click(await screen.findByRole('button', { name: 'Sign in with Microsoft' }));
  await screen.findByText(/The app waits for it/);
  expect(openLink).toHaveBeenCalledExactlyOnceWith(address);
  expect(screen.queryByText('Another site')).toBeNull();

  now = { state: 'signed_in', account: 'sample.person@contoso.example', address: null };
  await vi.advanceTimersByTimeAsync(1600);
  await screen.findByText('Signed in as sample.person@contoso.example.');
  await screen.findByRole('button', { name: /Open “Claims/ });
});

const bucket = {
  ...source,
  kind: 's3',
  kind_label: 'Amazon S3',
  addresses: [
    {
      name: 's3.eu-central-1.amazonaws.com',
      host: 's3.eu-central-1.amazonaws.com',
      port: 443,
      is_internal: false,
      is_allowed: true,
    },
  ],
  settings: {
    store: 'amazon',
    region: 'eu-central-1',
    sign_in: 'keys',
    key_id: 'AKIAMADEUP',
    bucket: 'claims-documents',
    prefix: 'contracts/',
    place: '',
  } as Record<string, unknown>,
};
const FAR = 's3.us-west-2.amazonaws.com';
const far = (is_allowed: boolean) => ({
  ...bucket,
  addresses: [{ ...bucket.addresses[0], name: FAR, host: FAR, is_allowed }],
});

it('connects a bucket, and goes on to the files when its name is known', async () => {
  const { calls } = play({
    'GET /languages': () => [200, []],
    'GET /connections': () => [200, list()],
    'POST /connections': () => [201, bucket],
  });
  open('sources');
  await screen.findByText('No sources yet');
  fireEvent.click(screen.getAllByRole('button', { name: 'Connect a source' })[0] as HTMLElement);
  fireEvent.click(screen.getByLabelText(/In Amazon S3/));
  type('Region of the bucket', 'eu-central-1');
  type('Access key ID', 'AKIAMADEUP');
  type('Secret access key', 'made-up');
  type(/^Bucket/, 'claims-documents/contracts');
  type(/^Start of the names/, 'contracts/');
  type('Name', 'Claims');
  onlyTheProject();
  fireEvent.click(screen.getByLabelText('Let the app connect to s3.eu-central-1.amazonaws.com'));
  fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
  await screen.findByText('Enter only the name of the bucket, without a path.');
  type(/^Bucket/, 'claims-documents');
  fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
  await screen.findByText('The files of the source');
  const sent = calls.find(({ call }) => call === 'POST /connections')?.body;
  expect(sent).toMatchObject({
    kind: 's3',
    settings: { store: 'amazon', bucket: 'claims-documents', prefix: 'contracts/' },
    secrets: { secret_key: 'made-up' },
    allow_addresses: ['s3.eu-central-1.amazonaws.com'],
  });
  expect(JSON.stringify((sent as { settings: object }).settings)).not.toContain('made-up');
});

it('asks again when the bucket is at another address', async () => {
  let now: object = bucket;
  const { calls } = play({
    [`GET ${HERE}`]: () => [200, now],
    [`GET ${HERE}/places`]: () => [
      200,
      [
        {
          id: 'bucket/far/',
          kind: 'bucket',
          name: 'far',
          settings: { bucket: 'far', prefix: '', region: 'us-west-2' },
        },
      ],
    ],
    [`PATCH ${HERE}`]: () => {
      now = far('allow_addresses' in now);
      return [200, now];
    },
  });
  open('place');
  fireEvent.click(await screen.findByRole('button', { name: 'Read “far”' }));
  await screen.findByText(FAR);
  expect(screen.queryByText('The files of the source')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Allow' }));
  await screen.findByText('The files of the source');
  const [choice, yes] = calls.filter(({ call }) => call.startsWith('PATCH'));
  expect(choice?.body).toMatchObject({ settings: { region: 'us-west-2' }, allow_addresses: [] });
  expect(yes?.body).toMatchObject({ allow_addresses: [FAR] });
});

it('asks nothing of the source before its address is allowed', async () => {
  const { calls } = play({ [`GET ${HERE}`]: () => [200, far(false)] });
  open('place');
  await screen.findByText('This source needs an address that you have not allowed');
  expect(calls.some(({ call }) => call.includes('/places'))).toBe(false);
});

it('shows the place of a bucket on the source', async () => {
  play({ 'GET /languages': () => [200, []], [`GET ${HERE}`]: () => [200, bucket] });
  open('source');
  await screen.findByText('claims-documents, contracts/');
  expect(screen.getByText('s3.eu-central-1.amazonaws.com')).toBeTruthy();
});

it('names the same addresses as the engine', () => {
  const amazon = { store: 'amazon', region: 'cn-north-1' };
  expect(s3.addresses(amazon)).toEqual(['s3.cn-north-1.amazonaws.com.cn']);
  expect(s3.addresses({ ...amazon, region: 'eu-west-1', role: 'arn:aws:iam::1:role/a' })).toEqual([
    's3.eu-west-1.amazonaws.com',
    'sts.eu-west-1.amazonaws.com',
  ]);
  const own = { store: 'inside', address: 'http://minio.company.example:9000/' };
  expect(s3.addresses(own)).toEqual(['minio.company.example:9000']);
  expect(s3.addresses({ store: 'inside', address: 'http://a.example' })).toEqual(['a.example:80']);
  expect(s3.addresses({ store: 'inside', address: 'https://a.example/b' })).toEqual(['your store']);
  for (const account of ['contosoclaims', 'https://contosoclaims.blob.core.windows.net/']) {
    expect(azureBlob.addresses({ account, sign_in: 'key' })).toEqual([
      'contosoclaims.blob.core.windows.net',
    ]);
  }
  const asUser = { account: 'contosoclaims', sign_in: 'user' };
  expect(azureBlob.addresses(asUser)).toContain('login.microsoftonline.com');
  const copied = 'https://contosoclaims.blob.core.windows.net/box?sig=made-up';
  expect(azureBlob.addresses({ account: copied, sign_in: 'key' })).toEqual([
    'your storage account',
  ]);
});
