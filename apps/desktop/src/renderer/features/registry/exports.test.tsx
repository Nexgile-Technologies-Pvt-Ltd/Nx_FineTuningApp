import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import { ExportScreen } from './ExportScreen';
import { ImportScreen } from './ImportScreen';

const VERSION = '01900000-0000-7000-8017-000000000001';
const LINE = '01900000-0000-7000-8000-000000000009';

const licence: Schemas['ListedLicence'] = {
  applies_to: 'Sample student, the weights',
  name: 'Apache License',
  version: '2.0',
  url: 'https://www.apache.org/licenses/LICENSE-2.0',
  read_on: '2026-12-01',
  summary: 'You can use, change and pass it on.',
  conditions: [],
};

const choice: Schemas['ExportChoice'] = {
  version_name: 'v3',
  line_name: 'Sample line',
  model: [{ name: 'adapter_model.safetensors', size_bytes: 2_000_000, reason: null }],
  base: { name: 'Sample student', size_bytes: 1_000_000_000, reason: null },
  datasets: [
    { name: 'Sample claims, version 2', size_bytes: null, reason: null },
    { name: 'Old claims', size_bytes: null, reason: 'It was deleted.' },
  ],
  tests: [
    { name: 'Sample tests', version: 1, open_cases: 80, blind_cases: 20, can_open_blind: true },
  ],
  licences: [licence],
};

const made: Schemas['ExportView'] = {
  id: 'e1',
  file_name: 'sample-line-v3.zip',
  size_bytes: 2_100_000,
  made_at: '2026-12-01T09:00:00Z',
  files: [{ path: 'README.md', sha256: 'ab'.repeat(32), size_bytes: 1200, kind: 'guide' }],
  datasets: [],
  tests: [],
  left_out: [{ what: 'Old claims', reason: 'It was deleted.' }],
  is_signed: true,
};

const received: Schemas['ReceivedView'] = {
  id: 'i1',
  size_bytes: 2_100_000,
  line_name: 'Sample line',
  number: 3,
  made_at: '2026-12-01T09:00:00Z',
  made_with: 'Nx FineTuningApp 0.1.0',
  sample_data: true,
  base_name: 'Sample student',
  owner_name: 'Dana Sample',
  file_count: 14,
  datasets: [
    {
      version_id: 'd1',
      name: 'Sample claims',
      number: 2,
      role: 'training',
      digest: 'cd'.repeat(32),
      row_count: 40,
      folder: 'datasets/sample-claims-v2',
      rows_left_out: 0,
    },
  ],
  tests: [
    {
      test_set_id: 't1',
      name: 'Sample tests',
      version: 2,
      path: 'tests/sample-tests-v2.jsonl',
      open_cases: 80,
      blind_cases: 20,
      has_blind_cases: false,
    },
  ],
  licences: [licence],
  key_fingerprint: 'SHA256:sample',
  key_state: 'unknown',
};

type Bridge = NonNullable<Window['nx']>;
type Answers = Record<string, [number, unknown]>;

function playEngine(answers: Answers, parts: Partial<NxBridge> = {}) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1/registry', '').split('?');
    const [status, body] = answers[`${method} ${address}`] ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request, ...parts } as Bridge;
  return request;
}

const sent = (request: ReturnType<typeof playEngine>) =>
  request.mock.calls
    .map(([call]) => call)
    .filter((call) => call.method === 'POST')
    .map((call) => JSON.parse(call.body ?? '{}'));

const bytes = (value: unknown) => new TextEncoder().encode(JSON.stringify(value));

const answer = (status: number, value: unknown) => ({
  status,
  ok: status < 400,
  headers: {},
  body: bytes(value),
});

function showExport() {
  render(
    <MemoryRouter>
      <ExportScreen params={{ id: VERSION }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
}

function showImport() {
  render(
    <MemoryRouter>
      <ImportScreen />
    </MemoryRouter>,
  );
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const EXPORT: Answers = {
  [`GET /versions/${VERSION}/export`]: [200, choice],
  [`POST /versions/${VERSION}/export`]: [201, made],
};

it('says what an export holds, and why something cannot be in it', async () => {
  playEngine(EXPORT);
  showExport();
  await screen.findByRole('heading', { name: 'Export Sample line, v3' });
  expect(screen.getByLabelText<HTMLInputElement>(/The base model, Sample student/).checked).toBe(
    false,
  );
  expect(screen.getByText(/cannot be in the export. It was deleted/)).toBeTruthy();
  const terms = screen.getByRole('link', { name: 'Apache License 2.0' });
  expect(terms.getAttribute('href')).toBe(licence.url);
});

it('takes the blind cases only after a warning and with a reason', async () => {
  const request = playEngine(EXPORT);
  showExport();
  fireEvent.click(await screen.findByLabelText('Also the blind test cases'));
  expect(screen.getByText(/This uses up the blind cases for good/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Prepare the export' }));
  await screen.findByText('Write why the blind cases have to leave the app.');
  expect(sent(request)).toEqual([]);
  fireEvent.change(screen.getByLabelText('Why the blind cases have to leave the app'), {
    target: { value: ' The auditor asks for them. ' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Prepare the export' }));
  await screen.findByRole('heading', { name: 'The export is ready' });
  expect(sent(request)).toEqual([
    { base: false, datasets: true, tests: true, blind_reason: 'The auditor asks for them.' },
  ]);
  expect(screen.getByText('sample-line-v3.zip')).toBeTruthy();
});

it('does not ask for blind cases when the tests stay here', async () => {
  const request = playEngine(EXPORT);
  showExport();
  fireEvent.click(await screen.findByLabelText('Also the blind test cases'));
  fireEvent.click(screen.getByLabelText('The open test cases'));
  expect(screen.queryByLabelText('Also the blind test cases')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Prepare the export' }));
  await screen.findByRole('heading', { name: 'The export is ready' });
  expect(sent(request)).toEqual([
    { base: false, datasets: true, tests: false, blind_reason: null },
  ]);
});

function playSaving(freeBytes: number) {
  const download = vi.fn(async () => answer(200, {}));
  const release = vi.fn(async () => undefined);
  const chooseSave = vi.fn(async () => ({
    id: 'h1',
    kind: 'save' as const,
    name: 'x.zip',
    freeBytes,
  }));
  playEngine(EXPORT, {
    api: { download } as unknown as NxBridge['api'],
    files: { chooseSave, release } as unknown as NxBridge['files'],
  });
  return { download, release, chooseSave };
}

async function save() {
  showExport();
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare the export' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Save the file' }));
}

it('writes the file to the place that the user chose', async () => {
  const { download, release, chooseSave } = playSaving(1e12);
  await save();
  await screen.findByText('The export is written');
  expect(chooseSave).toHaveBeenCalledWith({ suggestedName: 'sample-line-v3.zip' });
  expect(download).toHaveBeenCalledWith({
    path: '/api/v1/registry/exports/e1/file',
    query: {},
    to: 'h1',
  });
  expect(release).toHaveBeenCalledWith(['h1']);
});

it('starts no file that is larger than the free space', async () => {
  const { download, release } = playSaving(1_000_000);
  await save();
  await screen.findByText(/There is not enough space at this place/);
  expect(screen.getByText(/Choose another drive/)).toBeTruthy();
  expect(download).not.toHaveBeenCalled();
  expect(release).toHaveBeenCalledWith(['h1']);
});

const IMPORT: Answers = {
  'GET /lines': [200, [{ id: LINE, name: 'Sample line', project_id: 'p' }]],
  'POST /imports/i1': [
    200,
    {
      version_id: VERSION,
      version_name: 'v1',
      needs_decision: true,
      datasets: [
        { name: 'Sample claims', version_id: 'n1', has_same_digest: true, problem: null },
        { name: 'Other', version_id: null, has_same_digest: false, problem: 'It has no rows.' },
      ],
      tests: [{ name: 'Sample tests, version 2', test_set_id: 'n2', problem: null }],
    } satisfies Schemas['ImportedView'],
  ],
  'DELETE /imports/i1': [204, null],
};

function playUpload(result: ReturnType<typeof answer>) {
  const upload = vi.fn(async () => result);
  const release = vi.fn(async () => undefined);
  const choose = vi.fn(async () => [{ id: 'h2', kind: 'file' as const, name: 'x.zip' }]);
  const request = playEngine(IMPORT, {
    api: { upload } as unknown as NxBridge['api'],
    files: { choose, release } as unknown as NxBridge['files'],
  });
  return { request, upload, release };
}

it('shows what is in a file before it adds anything', async () => {
  const { request, upload, release } = playUpload(answer(201, received));
  showImport();
  fireEvent.click(screen.getByRole('button', { name: 'Choose files' }));
  await screen.findByRole('heading', { name: 'What is in the file' });
  expect(upload).toHaveBeenCalledWith({
    path: '/api/v1/registry/imports',
    files: [{ field: 'file', handle: 'h2' }],
  });
  expect(release).toHaveBeenCalledWith(['h2']);
  expect(screen.getByText('Sample data')).toBeTruthy();
  expect(screen.getByText(/You do not know the key/)).toBeTruthy();
  expect(sent(request)).toEqual([]);
});

it('adds the version to a line, with a note about where it came from', async () => {
  const { request } = playUpload(answer(201, received));
  showImport();
  fireEvent.click(screen.getByRole('button', { name: 'Choose files' }));
  const line = await screen.findByLabelText<HTMLSelectElement>('Model line');
  expect(line.value).toBe(LINE);
  fireEvent.click(screen.getByRole('button', { name: 'Import the version' }));
  await screen.findByText('Write where the file comes from.');
  expect(sent(request)).toEqual([]);
  fireEvent.change(screen.getByLabelText('Where does the file come from?'), {
    target: { value: 'The team in Pune' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Import the version' }));
  await screen.findByRole('heading', { name: 'v1 is imported' });
  expect(sent(request)).toEqual([
    { line_id: LINE, note: 'The team in Pune', with_datasets: true, with_tests: true },
  ]);
  expect(screen.getByRole('link', { name: 'Sample tests, version 2' }).getAttribute('href')).toBe(
    '/evaluation/test-sets/n2',
  );
  expect(screen.getByText(/It has no rows/)).toBeTruthy();
  expect(screen.getByText(/not loaded before you decide/)).toBeTruthy();
});

it('forgets the file when the user cancels', async () => {
  const { request } = playUpload(answer(201, received));
  showImport();
  fireEvent.click(screen.getByRole('button', { name: 'Choose files' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
  await screen.findByRole('button', { name: 'Choose files' });
  await waitFor(() => expect(request.mock.calls.map(([call]) => call.method)).toContain('DELETE'));
});

it('says why a file is refused', async () => {
  playUpload(
    answer(400, {
      code: 'registry.not_an_export',
      detail: 'The file is cut off.',
      next_step: 'Copy it again from where you got it.',
    }),
  );
  showImport();
  fireEvent.click(screen.getByRole('button', { name: 'Choose files' }));
  await screen.findByText(/The file is cut off/);
  expect(screen.getByRole('button', { name: 'Choose files' })).toBeTruthy();
});

it.each([
  [2 ** 32 - 1, false],
  [2 ** 32, true],
])('says when a file of %i bytes does not fit on a common USB stick', async (size, says) => {
  const [address = ''] = Object.keys(EXPORT).filter((it) => it.startsWith('POST'));
  const [status] = EXPORT[address] ?? [0];
  playEngine({ ...EXPORT, [address]: [status, { ...made, size_bytes: size }] });
  showExport();
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare the export' }));
  await screen.findByRole('heading', { name: 'The export is ready' });
  expect(screen.queryByText('The file is larger than 4 GB') !== null).toBe(says);
});
