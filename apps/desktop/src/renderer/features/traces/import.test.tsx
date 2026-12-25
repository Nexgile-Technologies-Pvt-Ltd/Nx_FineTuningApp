import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import { ImportScreen } from './ImportScreen';
import {
  AGENT,
  type Answer,
  agent,
  agents,
  importFile,
  imported,
  PROJECT,
  play,
  trial,
} from './testing';

const SEND = `POST /agents/${AGENT}/files`;

function open(answers: Record<string, Answer>) {
  const calls = play({
    'GET /agents': () => [200, agents(agent())],
    'GET /imports': () => [200, []],
    [SEND]: () => [201, importFile()],
    'POST /imports/import-1/trial': () => [200, trial()],
    'DELETE /imports/import-1': () => [204, null],
    ...answers,
  });
  render(
    <MemoryRouter>
      <ImportScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
  return calls;
}

async function chooseFile(name = 'sample.jsonl') {
  await screen.findByText('File with traces');
  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  // The bytes of a file of jsdom cannot be read here, those of an answer can.
  const file = Object.assign(await new Response('{}').blob(), { name });
  fireEvent.change(input, { target: { files: [file] } });
}

const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.nx = undefined;
});

it('goes from a file to an import', async () => {
  let started = false;
  const calls = open({
    'GET /imports': () => [200, started ? [imported()] : []],
    'POST /imports/import-1/start': () => {
      started = true;
      return [202, imported({ state: 'running' })];
    },
  });
  expect(await screen.findByText('There is none yet.')).toBeTruthy();
  await chooseFile();
  expect(await screen.findByText('Langfuse: observations')).toBeTruthy();
  expect(calls.find((it) => it.call === SEND)?.query.get('name')).toBe('sample.jsonl');
  // What the app proposes is chosen already, and three entries show whether it fits.
  expect(screen.getByLabelText<HTMLSelectElement>('Question').value).toBe('/input');
  expect(await screen.findByText('5 requests of 6 can be stored.')).toBeTruthy();
  expect(screen.getByText('SAMPLE: I am [PERSON].')).toBeTruthy();
  expect(screen.getAllByRole('option', { name: 'metadata › a/b' }).length).toBeGreaterThan(0);

  fireEvent.change(screen.getByLabelText(/^Person/), { target: { value: '/user_id' } });
  await waitFor(() => {
    const last = calls.filter((it) => it.call.endsWith('/trial')).at(-1)?.body;
    expect(last).toMatchObject({ paths: { user: '/user_id' } });
  });
  press('Import the traces');
  expect(await screen.findByText(/4 traces stored of 6 read/)).toBeTruthy();
  expect(screen.getByText(/1 was there already/)).toBeTruthy();
  expect(calls.find((it) => it.call.endsWith('/start'))?.body).toEqual({
    unit: 'calls',
    paths: {
      input: '/input',
      output: '/output',
      user: '/user_id',
      consent: '/metadata/consent',
    },
    yes_value: 'true',
    everybody_agreed: '',
    keep_days: 30,
    local_only: true,
  });
});

it('needs the consent, from a field or from a person', async () => {
  const calls = open({ 'POST /imports/import-1/start': () => [202, imported()] });
  await chooseFile();
  const consent = await screen.findByLabelText('Consent');
  fireEvent.change(consent, { target: { value: '' } });
  press('Import the traces');
  expect(await screen.findByText(/^Write down why everybody in this file/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Why everybody in this file has agreed'), {
    target: { value: 'They signed. Made up.' },
  });
  press('Import the traces');
  await waitFor(() =>
    expect(calls.find((it) => it.call.endsWith('/start'))?.body).toMatchObject({
      everybody_agreed: 'They signed. Made up.',
      paths: { input: '/input', output: '/output' },
    }),
  );
});

it('says why a file cannot be read, and takes the next one', async () => {
  let version = '1.99.0';
  open({
    [SEND]: () =>
      version
        ? [
            422,
            {
              title: 'Not valid',
              status: 422,
              code: 'traces.file_version_unknown',
              detail: `This file follows version ${version} of the conventions.`,
              next_step: 'Export it with an older version.',
            },
          ]
        : [201, importFile()],
  });
  await chooseFile();
  expect(await screen.findByText(/follows version 1.99.0/)).toBeTruthy();
  expect(screen.getByText('Export it with an older version.')).toBeTruthy();
  version = '';
  await chooseFile('other.jsonl');
  expect(await screen.findByText('What this import would do')).toBeTruthy();
});

it('lets the user put a file back', async () => {
  const calls = open({});
  await chooseFile();
  await screen.findByText('What this import would do');
  press('Cancel');
  expect(await screen.findByText('Choose a file')).toBeTruthy();
  expect(calls.some((it) => it.call === 'DELETE /imports/import-1')).toBe(true);
});

it('shows why there are no examples', async () => {
  open({
    'POST /imports/import-1/trial': () => [
      200,
      trial({ examples: [], problem: 'The clean-up does not work.' }),
    ],
  });
  await chooseFile();
  expect(await screen.findByText('The clean-up does not work.')).toBeTruthy();
});

it('follows an import that runs, and stops it', async () => {
  let state = 'running';
  const calls = open({
    'GET /imports': () => [200, [imported({ state, stored: 1, read: 2, known: 0, left_out: {} })]],
    'DELETE /imports/import-1': () => {
      state = 'cancelled';
      return [204, null];
    },
  });
  expect(await screen.findByText('Running')).toBeTruthy();
  await waitFor(
    () => expect(calls.filter((it) => it.call === 'GET /imports').length).toBeGreaterThan(1),
    { timeout: 3000 },
  );
  press('Stop the import');
  expect(await screen.findByText('Cancelled')).toBeTruthy();
});

it('sends the file from the disk in the desktop app', async () => {
  open({});
  const upload = vi.fn(async () => ({
    ok: true,
    status: 201,
    body: new TextEncoder().encode(JSON.stringify(importFile({ file_name: 'from disk.jsonl' }))),
  }));
  const release = vi.fn(async () => undefined);
  const choose = vi.fn(async () => [{ id: 'handle-1', name: 'from disk.jsonl' }]);
  window.nx = {
    ...window.nx,
    api: { upload },
    files: { choose, release },
  } as unknown as NxBridge;
  cleanup();
  render(
    <MemoryRouter>
      <ImportScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
  const drop = await screen.findByRole('group', { name: 'File with traces' });
  fireEvent.click(drop.querySelector('button') as HTMLButtonElement);
  expect(await screen.findByText('from disk.jsonl')).toBeTruthy();
  expect(upload).toHaveBeenCalledWith({
    path: `/api/v1/traces/agents/${AGENT}/files`,
    files: [{ field: 'file', handle: 'handle-1' }],
  });
  expect(release).toHaveBeenCalledWith(['handle-1']);
});
