import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import { PlaceScreen } from './PlaceScreen';
import { SourceScreen } from './SourceScreen';
import { SourcesScreen } from './SourcesScreen';
import { list, play } from './testing';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const SOURCE = '01900000-0000-7000-8000-000000000001';
const HERE = `/connections/${SOURCE}`;
const CLIENT = '0a1b2c3d-0000-4000-8000-00000000000c';
const SITE = 'https://contoso.sharepoint.com/sites/Claims';

const allowed = (is_allowed: boolean) =>
  ['contoso.sharepoint.com', 'graph.microsoft.com', 'login.microsoftonline.com'].map((host) => ({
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
    allow_addresses: true,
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
