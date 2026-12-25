import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import type { ScreenProps } from '../../app/feature';
import { DocumentsScreen } from './DocumentsScreen';
import { SourceScreen } from './SourceScreen';
import { SourcesScreen } from './SourcesScreen';
import { list, play } from './testing';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const SOURCE = '01900000-0000-7000-8000-000000000001';

const report = {
  id: 'sync-1',
  source_id: SOURCE,
  trigger: 'manual',
  state: 'finished',
  started_at: '2026-12-25T09:00:00Z',
  finished_at: '2026-12-25T09:01:00Z',
  counts: { found: 1000, added: 980, skipped: 20, skipped_by_reason: { online_only: 12 } },
  error: null,
  error_next_step: null,
};

const source = {
  id: SOURCE,
  project_id: PROJECT,
  name: 'Sample share',
  kind: 'local_folder',
  kind_label: 'Folder on this computer',
  settings: { folder: '/made up/share', download_online_files: false },
  rules: { include: [], exclude: ['drafts/**'], media_types: [] },
  reading: { languages: ['en'] },
  created_at: '2026-12-25T08:00:00Z',
  updated_at: '2026-12-25T08:00:00Z',
  documents_by_state: { ready: 980, skipped: 20 },
  last_sync: report as object | null,
};

function open(Screen: (props: ScreenProps) => React.ReactNode, params = {}, query = '') {
  render(
    <MemoryRouter>
      <Screen params={params} query={new URLSearchParams(`project=${PROJECT}${query}`)} />
    </MemoryRouter>,
  );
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
  vi.useRealTimers();
  window.nx = undefined;
});

it('asks for a project when none is open', () => {
  render(
    <MemoryRouter>
      <SourcesScreen params={{}} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
  expect(screen.getByText('No project is open')).toBeTruthy();
});

const languages = [
  { code: 'ar', name: 'Arabic' },
  { code: 'en', name: 'English' },
];

it('connects a folder, then syncs it at once', async () => {
  const saved: unknown[] = [];
  const { calls } = play({
    'GET /languages': () => [200, languages],
    'GET /connections': () => [200, list(...saved)],
    'POST /connections': () => {
      saved.push({ ...source, last_sync: null });
      return [201, source];
    },
    [`POST /connections/${SOURCE}/syncs`]: () => [202, { job_id: 'job-1' }],
  });
  open(SourcesScreen);
  await screen.findByText('No sources yet');
  fireEvent.click(screen.getAllByRole('button', { name: 'Connect a folder' })[0] as HTMLElement);
  fireEvent.click(screen.getByRole('button', { name: 'Connect folder' }));
  await screen.findByText('Enter the path of the folder.');

  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sample share' } });
  fireEvent.change(screen.getByLabelText('Folder'), { target: { value: ' /made up/share ' } });
  fireEvent.change(screen.getByLabelText(/Leave these files out/), {
    target: { value: 'drafts/**\n\n*.tmp\n' },
  });
  await screen.findAllByRole('option', { name: 'Arabic' });
  fireEvent.change(screen.getByLabelText('Language of scanned pages'), { target: { value: 'ar' } });
  fireEvent.change(screen.getByLabelText(/Second language/), { target: { value: 'en' } });
  fireEvent.click(screen.getByRole('button', { name: 'Connect folder' }));
  await screen.findByRole('grid', { name: 'Sources' });
  expect(calls.find(({ call }) => call === 'POST /connections')?.body).toMatchObject({
    project_id: PROJECT,
    kind: 'local_folder',
    settings: { folder: '/made up/share', download_online_files: false },
    rules: { include: [], exclude: ['drafts/**', '*.tmp'] },
    reading: { languages: ['ar', 'en'] },
  });
  await waitFor(() =>
    expect(calls.some(({ call }) => call === `POST /connections/${SOURCE}/syncs`)).toBe(true),
  );
});

it('shows the reason when the folder is refused, and keeps what was typed', async () => {
  play({
    'GET /connections': () => [200, list()],
    'POST /connections': () => [
      422,
      {
        code: 'sources.settings_not_valid',
        status: 422,
        title: 'Not valid',
        detail: 'These settings are missing or not valid: folder.',
        next_step: 'Correct them and save again.',
      },
    ],
  });
  open(SourcesScreen);
  const [connect] = await screen.findAllByRole('button', { name: 'Connect a folder' });
  fireEvent.click(connect as HTMLElement);
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Share' } });
  fireEvent.change(screen.getByLabelText('Folder'), { target: { value: 'x' } });
  fireEvent.click(screen.getByRole('button', { name: 'Connect folder' }));
  await screen.findByText(/missing or not valid/);
  expect((screen.getByLabelText('Folder') as HTMLInputElement).value).toBe('x');
});

it('follows a sync until it ends', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const running = { ...report, id: 'sync-2', state: 'running', counts: { read: 3, to_read: 9 } };
  let now: unknown = { ...source, last_sync: report };
  play({
    'GET /connections': () => [200, list(now)],
    [`POST /connections/${SOURCE}/syncs`]: () => [202, { job_id: 'job-1' }],
  });
  open(SourcesScreen);
  const button = await screen.findByRole('button', { name: 'Sync “Sample share” now' });
  fireEvent.click(button);
  await waitFor(() => expect(button.getAttribute('aria-busy')).toBe('true'));
  now = { ...source, last_sync: running };
  await vi.advanceTimersByTimeAsync(1100);
  await screen.findByText('3 of 9');
  now = { ...source, last_sync: { ...report, id: 'sync-2' } };
  await vi.advanceTimersByTimeAsync(1100);
  await screen.findByText('Finished');
  expect(button.getAttribute('aria-busy')).toBeNull();
});

it('uploads from disk in the desktop app, and says which files were refused', async () => {
  const { bridge, calls } = play({
    'GET /connections': () => [200, list()],
    'POST /uploads': () => [201, { source_id: SOURCE, batch_id: 'batch' }],
    [`POST /uploads/${SOURCE}/batch/finish`]: () => [202, { job_id: 'job-1' }],
  });
  const upload = vi.fn<NxBridge['api']['upload']>(async ({ files }) =>
    files[0]?.handle === 'h2'
      ? {
          status: 413,
          ok: false,
          headers: {},
          body: new TextEncoder().encode(
            JSON.stringify({ code: 'x', detail: 'It is too large.', next_step: 'Split it.' }),
          ),
        }
      : { status: 200, ok: true, headers: {}, body: new Uint8Array() },
  );
  const release = vi.fn(async () => {});
  bridge.api = { upload } as unknown as NxBridge['api'];
  bridge.files = {
    choose: async () => [
      { id: 'h1', kind: 'file', name: 'good.pdf' },
      { id: 'h2', kind: 'file', name: 'huge.pdf' },
      { id: 'h3', kind: 'folder', name: 'Claims' },
    ],
    release,
  } as unknown as NxBridge['files'];
  open(SourcesScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Choose files' }));
  await screen.findByText('1 file has arrived.');
  expect(upload).toHaveBeenCalledWith({
    path: `/api/v1/sources/uploads/${SOURCE}/batch/files`,
    files: [{ field: 'files', handle: 'h1' }],
  });
  expect(screen.getByText(/It is too large. Split it./)).toBeTruthy();
  expect(screen.getByText(/Connect it as a source/)).toBeTruthy();
  expect(calls.filter(({ call }) => call.endsWith('/finish'))).toHaveLength(1);
  expect(release).toHaveBeenCalledTimes(2);
});

it('asks before it downloads files that are only online', async () => {
  const { calls } = play({
    [`GET /connections/${SOURCE}`]: () => [200, source],
    [`GET /connections/${SOURCE}/syncs`]: () => [200, list(report)],
    [`PATCH /connections/${SOURCE}`]: () => [200, source],
    [`POST /connections/${SOURCE}/syncs`]: () => [202, { job_id: 'job-1' }],
  });
  open(SourceScreen, { sourceId: SOURCE });
  await screen.findByText(/12 files are only in OneDrive or iCloud/);
  await screen.findByText('1,000 files found: 980 added, 20 skipped.');
  fireEvent.click(screen.getByRole('button', { name: 'Download and read them' }));
  await waitFor(() =>
    expect(calls.find(({ call }) => call.startsWith('PATCH'))?.body).toMatchObject({
      settings: { folder: '/made up/share', download_online_files: true },
    }),
  );
});

it('changes the languages of uploads, and nothing else of them', async () => {
  const uploads = { ...source, kind: 'uploads', name: 'Uploads', settings: {}, last_sync: null };
  const { calls } = play({
    'GET /languages': () => [200, languages],
    [`GET /connections/${SOURCE}`]: () => [200, uploads],
    [`GET /connections/${SOURCE}/syncs`]: () => [200, list()],
    [`PATCH /connections/${SOURCE}`]: () => [200, uploads],
  });
  open(SourceScreen, { sourceId: SOURCE });
  fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
  expect(screen.queryByRole('button', { name: 'Sync now' })).toBeNull();
  await screen.findAllByRole('option', { name: 'Arabic' });
  fireEvent.change(screen.getByLabelText('Language of scanned pages'), { target: { value: 'ar' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
  await waitFor(() =>
    expect(calls.find(({ call }) => call.startsWith('PATCH'))?.body).toEqual({
      reading: { languages: ['ar'] },
      session_only: false,
    }),
  );
});

it('says for each skipped file why, and what to do', async () => {
  const { calls } = play({
    [`GET /connections/${SOURCE}`]: () => [200, source],
    [`GET /connections/${SOURCE}/syncs`]: () => [200, list(report)],
    'GET /syncs/sync-1/entries': () => [
      200,
      list({
        id: 'entry-1',
        kind: 'skipped',
        path: 'HR/locked.pdf',
        previous_path: null,
        document_id: null,
        code: 'password',
        message: 'The file is protected with a password.',
        next_step: 'Save a copy without a password.',
      }),
    ],
  });
  open(SourceScreen, { sourceId: SOURCE });
  fireEvent.click(await screen.findByText('1,000 files found: 980 added, 20 skipped.'));
  await screen.findByRole('grid', { name: 'Files' });
  fireEvent.change(screen.getByLabelText('Show'), { target: { value: 'skipped' } });
  await waitFor(() => expect(calls.at(-1)?.query.get('kind')).toBe('skipped'));
  const files = await screen.findByRole('grid', { name: 'Files' });
  fireEvent.click(await within(files).findByText('HR/locked.pdf'));
  expect(screen.getByText('Save a copy without a password.')).toBeTruthy();
});

it('filters the documents, and offers a way back when nothing matches', async () => {
  const { calls } = play({
    'GET /connections': () => [200, list(source)],
    'GET /documents': () => [200, list()],
  });
  open(DocumentsScreen, {}, `&source=${SOURCE}`);
  await screen.findByText('No document matches');
  const [first] = calls.filter(({ call }) => call === 'GET /documents');
  expect(first?.query.getAll('source_id')).toEqual([SOURCE]);
  expect(first?.query.getAll('state')).not.toContain('deleted');
  fireEvent.click(screen.getByRole('button', { name: 'Clear the filters' }));
  await screen.findByText('No documents yet');
});
