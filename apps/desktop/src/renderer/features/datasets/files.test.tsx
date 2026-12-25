import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { FilePreview, Import } from './api';
import { details, ID, open, playEngine, prepare, version } from './testing';

prepare();

const DIGEST = 'a'.repeat(64);
const stored = { digest: DIGEST, name: 'Sample.csv', size: 120 };

const preview: FilePreview = {
  container: 'csv',
  encoding: 'cp1252',
  encoding_guessed: true,
  looked_at: 2,
  skipped: 2,
  shapes: {},
  ignored: {},
  columns: ['Frage', 'Antwort'],
  suggested: {
    question: 'Frage',
    answer: null,
    worse_answer: null,
    system: null,
    category: null,
  },
  unknown_roles: ['narrator'],
  models: [],
  records: [
    {
      place: 2,
      excerpt: 'Wie lange?;Zehn Tage',
      shape: null,
      problem: 'The names of its fields say nothing to the app.',
      notes: [],
      messages: [],
      chosen: [],
      rejected: [],
      category: null,
    },
  ],
};

const understood: FilePreview = {
  ...preview,
  skipped: 1,
  shapes: { columns: 1 },
  records: [
    {
      place: 2,
      excerpt: '',
      shape: 'columns',
      problem: null,
      notes: [],
      messages: [
        { role: 'user', content: 'Wie lange?', learn: true },
        { role: 'assistant', content: 'Zehn Tage', learn: true },
      ],
      chosen: [],
      rejected: [],
      category: null,
    },
  ],
};

const done: Import = {
  id: '01900000-0000-7000-8000-0000000000e1',
  version_id: ID,
  job_id: '01900000-0000-7000-8000-0000000000f1',
  file: stored,
  settings: { roles: {}, split: 'train', licence: 'Our own data', written_by: 'people' },
  state: 'succeeded',
  reason: null,
  next_step: null,
  percent: 100,
  read: 2,
  added: 1,
  skipped: 1,
  noted: 0,
  ignored: { Nr: 1 },
  shapes: { columns: 1 },
  created_by: 'Kim',
  created_at: '2026-12-25T09:00:00Z',
  finished_at: '2026-12-25T09:00:05Z',
};

const bodies = (request: ReturnType<typeof playEngine>, end: string) =>
  request.mock.calls
    .filter(([call]) => call.method === 'POST' && call.path.split('?')[0]?.endsWith(end))
    .map(([call]) => JSON.parse(String(call.body)));

/** The desktop app sends the file from the disk: the screen only sees a handle. */
function playDesktop() {
  const bytes = (body: unknown) => new TextEncoder().encode(JSON.stringify(body));
  const upload = vi.fn(async () => ({ ok: true, status: 201, body: bytes(stored) }));
  const release = vi.fn(async () => {});
  Object.assign(window.nx ?? {}, {
    api: { upload },
    files: { choose: async () => [{ id: 'h1', kind: 'file', name: stored.name }], release },
  });
  return { upload, release };
}

it('looks at a file, lets the user explain it, and imports it', async () => {
  let imports: Import[] = [];
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, { items: [], next_cursor: null }],
    [`GET /versions/${ID}/imports`]: () => [200, imports],
    [`POST /files/${DIGEST}/preview`]: () => [
      200,
      bodies(request, '/preview').at(-1)?.settings.columns?.answer ? understood : preview,
    ],
    [`POST /versions/${ID}/imports`]: () => {
      imports = [done];
      return [201, { ...done, state: 'running', percent: 0 }];
    },
    [`GET /imports/${done.id}/notes`]: [
      200,
      {
        items: [
          {
            number: 1,
            place: 3,
            skipped: true,
            reason: 'The row has no answer to learn from.',
            excerpt: 'Warum?;',
          },
        ],
        next_cursor: null,
      },
    ],
  });
  const desktop = playDesktop();
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Import and export' }));
  await screen.findByText('No file was imported into this version');
  fireEvent.click(screen.getByRole('button', { name: 'Choose files' }));

  await screen.findByText('The names of its fields say nothing to the app.');
  expect(desktop.upload).toHaveBeenCalledWith({
    path: `/api/v1/datasets/versions/${ID}/files`,
    files: [{ field: 'file', handle: 'h1' }],
  });
  expect(desktop.release).toHaveBeenCalledWith(['h1']);
  // The questions about the file come one render after the records.
  await screen.findByText(/This is a guess, because the file does not say it/);
  expect(screen.getByLabelText('“narrator” is')).toBeDefined();
  // The guess of the app is filled in, and the user adds what it did not find.
  const question = screen.getByLabelText('Question') as HTMLSelectElement;
  await waitFor(() => expect(question.value).toBe('Frage'));
  fireEvent.change(screen.getByLabelText('Answer'), { target: { value: 'Antwort' } });
  await screen.findByText('Zehn Tage');

  await screen.findByText('Say who wrote the answers.');
  fireEvent.click(screen.getByLabelText('People'));
  await screen.findByText('Say what allows you to use this data.');
  fireEvent.change(screen.getByLabelText('What allows you to use this data'), {
    target: { value: ' Our own data ' },
  });
  await waitFor(() =>
    expect(screen.queryByText('The file has not been looked at yet.')).toBeNull(),
  );
  fireEvent.click(screen.getByRole('button', { name: 'Import the file' }));
  await screen.findByText('Rows added');
  const [sent] = bodies(request, '/imports');
  expect(sent).toMatchObject({
    digest: DIGEST,
    name: 'Sample.csv',
    settings: {
      columns: { question: 'Frage', answer: 'Antwort' },
      written_by: 'people',
      model_id: null,
      licence: 'Our own data',
    },
  });
  expect(screen.getByText('Nr (1)')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Show the notes' }));
  const notes = within(await screen.findByRole('dialog', { name: 'Notes of the import' }));
  await notes.findByText('The row has no answer to learn from.');
  expect(notes.getByText('Line 3')).toBeDefined();
});

it('says why a file cannot be read', async () => {
  playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, { items: [], next_cursor: null }],
    [`GET /versions/${ID}/imports`]: [200, []],
    [`POST /files/${DIGEST}/preview`]: [
      422,
      {
        type: 'about:blank',
        title: 'The file cannot be read',
        status: 422,
        code: 'datasets.file_not_readable',
        detail: 'This is a ZIP file or a workbook, such as .xlsx.',
        next_step: 'Save the sheet as CSV.',
      },
    ],
  });
  playDesktop();
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Import and export' }));
  await screen.findByText('No file was imported into this version');
  fireEvent.click(screen.getByRole('button', { name: 'Choose files' }));
  await screen.findByText('This is a ZIP file or a workbook, such as .xlsx.');
  fireEvent.click(screen.getByRole('button', { name: 'Choose another file' }));
  await screen.findByRole('button', { name: 'Choose files' });
});

it('saves a version as a ZIP file, and says when a format has no place for a row', async () => {
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, { ...details, version: { ...version, state: 'frozen' } }],
    [`GET /versions/${ID}/rows`]: [200, { items: [], next_cursor: null }],
    [`GET /versions/${ID}/imports`]: [200, []],
    [`POST /versions/${ID}/package`]: () =>
      bodies(request, '/package').at(-1)?.format === 'csv'
        ? [
            409,
            {
              type: 'about:blank',
              title: 'Not possible',
              status: 409,
              code: 'datasets.format_not_possible',
              detail: 'A CSV table cannot hold row 7: it has several questions.',
              next_step: 'Export it in the chat format.',
            },
          ]
        : [201, { ...stored, name: 'Sample-v2-chat.zip' }],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Import and export' }));
  await screen.findByText(/This version is frozen. Start a new draft/);
  fireEvent.change(screen.getByLabelText('Format'), { target: { value: 'csv' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save as a ZIP file' }));
  await screen.findByText('A CSV table cannot hold row 7: it has several questions.');
  expect(click).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Format'), { target: { value: 'chat' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save as a ZIP file' }));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  const link = click.mock.contexts[0] as HTMLAnchorElement;
  expect(link.getAttribute('href')).toBe(
    `/api/v1/datasets/exports/${DIGEST}?project_id=${version.project_id}`,
  );
  expect(link.download).toBe('Sample-v2-chat.zip');
  click.mockRestore();
});
