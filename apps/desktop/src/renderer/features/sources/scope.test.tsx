import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ScopeScreen } from './ScopeScreen';
import { play } from './testing';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const SOURCE = '01900000-0000-7000-8000-000000000001';
const HERE = `/connections/${SOURCE}`;

const source = {
  id: SOURCE,
  project_id: PROJECT,
  name: 'Sample share',
  kind: 'local_folder',
  settings: { folder: '/made up/share' },
  rules: { include: [], exclude: [], media_types: [] },
  last_sync: null as object | null,
};

const count = {
  files: 1200,
  size_bytes: 3_500_000,
  files_without_size: 0,
  left_out: 0,
  left_out_examples: [] as string[],
  types: [
    { media_type: 'application/pdf', label: 'PDF', files: 900, size_bytes: 3_000_000 },
    { media_type: 'text/plain', label: 'Plain text', files: 280, size_bytes: 500_000 },
  ],
  skipped: [
    {
      code: 'empty',
      message: 'The file is empty.',
      next_step: 'Check the file at its source.',
      files: 20,
    },
  ],
  archives: 0,
  pdfs_opened: 20,
  scans: 90,
};

const preview = {
  id: '01900000-0000-7000-8000-0000000000bb',
  source_id: SOURCE,
  job_id: 'job-1',
  state: 'finished',
  started_at: '2026-12-25T09:00:00Z',
  finished_at: '2026-12-25T09:00:05Z',
  found: 1200,
  count: count as object | null,
  error: null as string | null,
  error_next_step: null as string | null,
};

function open() {
  const query = new URLSearchParams();
  render(
    <MemoryRouter>
      <Routes>
        <Route
          path="/"
          element={<ScopeScreen params={{ sourceId: SOURCE }} query={query} projectId={PROJECT} />}
        />
        <Route path="/sources/connections/:id" element={<p>The source</p>} />
      </Routes>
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

it('looks at a new source by itself, once, and says how far it is', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let now: object | null = null;
  const { calls } = play({
    [`GET ${HERE}`]: () => [200, source],
    [`GET ${HERE}/preview`]: () => [200, now],
    [`POST ${HERE}/preview`]: () => {
      now = { ...preview, state: 'running', found: 700, count: null };
      return [202, now];
    },
    [`POST ${HERE}/preview/count`]: () => [200, count],
  });
  open();
  await screen.findByText(/700 files so far/);
  now = preview;
  await vi.advanceTimersByTimeAsync(1100);
  await screen.findByText('About 90, estimated from 20 PDF files. Reading them takes longer.');
  expect(screen.getByText(/The app will skip 20 of these files/)).toBeTruthy();
  expect(calls.filter(({ call }) => call === `POST ${HERE}/preview`)).toHaveLength(1);
});

it('counts again while the rules change, then saves them and syncs', async () => {
  const { calls } = play({
    [`GET ${HERE}`]: () => [200, source],
    [`GET ${HERE}/preview`]: () => [200, preview],
    [`POST ${HERE}/preview/count`]: (_, body) => {
      const { exclude, media_types: types } = body as typeof source.rules;
      const fewer = { ...count, files: 777, left_out: 423, left_out_examples: ['Drafts/a.pdf'] };
      return [200, exclude.length + types.length > 0 ? fewer : count];
    },
    [`PATCH ${HERE}`]: () => [200, source],
    [`POST ${HERE}/syncs`]: () => [202, { job_id: 'job-2' }],
  });
  open();
  await screen.findByText('1,200');
  fireEvent.change(screen.getByLabelText(/Leave these files out/), {
    target: { value: 'Drafts/\n\n *.tmp\n' },
  });
  await screen.findByText('777');
  expect(screen.getByText('423, for example Drafts/a.pdf')).toBeTruthy();
  fireEvent.click(await screen.findByLabelText('Plain text: 280 files, 500 KB'));
  fireEvent.click(screen.getByRole('button', { name: 'Start the first sync' }));
  await screen.findByText('The source');
  const rules = {
    include: [],
    exclude: ['Drafts/', '*.tmp'],
    media_types: ['application/pdf'],
  };
  expect(calls.find(({ call }) => call.startsWith('PATCH'))?.body).toMatchObject({ rules });
  // The last change may still be counted while the rules are saved.
  const saved = calls.filter(({ call }) => !call.startsWith('GET') && !call.endsWith('/count'));
  expect(saved.map(({ call }) => call)).toEqual([`PATCH ${HERE}`, `POST ${HERE}/syncs`]);
});

it('asks what happens to known documents that new rules leave out', async () => {
  const { calls } = play({
    [`GET ${HERE}`]: () => [200, { ...source, last_sync: {} }],
    [`GET ${HERE}/preview`]: () => [200, preview],
    [`POST ${HERE}/preview/count`]: () => [200, count],
    [`PATCH ${HERE}`]: (_, body) =>
      'known_files' in (body as object)
        ? [200, source]
        : [
            409,
            {
              code: 'sources.known_files_outside_rules',
              status: 409,
              title: 'Not saved',
              detail: 'These rules leave out 12 documents that the app already has.',
              next_step: 'Say whether to keep or to exclude them.',
            },
          ],
    [`POST ${HERE}/syncs`]: () => [202, { job_id: 'job-2' }],
  });
  open();
  fireEvent.change(await screen.findByLabelText(/Read only these files/), {
    target: { value: '*.pdf' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save and sync' }));
  await screen.findByText('These rules leave out 12 documents that the app already has.');
  expect(calls.some(({ call }) => call.endsWith('/syncs'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: 'Keep them as they are' }));
  await screen.findByText('The source');
  await waitFor(() =>
    expect(calls.filter(({ call }) => call.startsWith('PATCH')).at(-1)?.body).toMatchObject({
      rules: { include: ['*.pdf'] },
      known_files: 'keep',
    }),
  );
});

it('says why a look failed, and looks again', async () => {
  const failed = {
    ...preview,
    state: 'failed',
    count: null,
    error: 'The folder /made up/share is not there.',
    error_next_step: 'Connect the drive.',
  };
  const { calls } = play({
    [`GET ${HERE}`]: () => [200, source],
    [`GET ${HERE}/preview`]: () => [200, failed],
    [`POST ${HERE}/preview`]: () => [202, failed],
  });
  open();
  await screen.findByText('The folder /made up/share is not there.');
  expect(screen.getByText('Connect the drive.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Look again' }));
  await waitFor(() => expect(calls.some(({ call }) => call === `POST ${HERE}/preview`)).toBe(true));
});
