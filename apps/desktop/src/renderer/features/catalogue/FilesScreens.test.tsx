import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, expect, it } from 'vitest';
import { FilesCard } from './FilesCard';
import { ImportScreen, repositoryOf } from './ImportScreen';
import { type Answers, playEngine } from './playEngine';
import type { Candidate, ModelAddress, ModelDetails, ModelFiles, ModelLoad } from './words';

// Every model, name, address and number in this file is made up.
const hub: ModelAddress = {
  id: 'hugging-face',
  name: 'Sample Hub',
  url: 'https://hub.example.com',
  hosts: ['hub.example.com', '*.files.example.com'],
  is_allowed: false,
  has_token: false,
  can_be_removed: false,
  set_by_organisation: false,
};
const model = {
  id: 'sample-open',
  name: 'Sample Open 8B',
  kind: 'open_weights',
  repository: 'sample/open-8b',
  revision: '1111111111111111111111111111111111111111',
} as ModelDetails;
const notHere: ModelFiles = {
  state: 'not_here',
  is_checking: false,
  size_bytes: 16_000_000_000,
  missing_bytes: 16_000_000_000,
  needed_bytes: 17_000_000_000,
  free_bytes: 90_000_000_000,
  seconds: 600,
  address: hub,
  came_from: null,
  kept_at: null,
  checked_at: null,
  weights_digest: null,
  file_count: null,
  unproven: [],
  added: [],
  gaps: [],
  folder: null,
  load: null,
  problem: null,
};
const here: ModelFiles = {
  ...notHere,
  state: 'here',
  missing_bytes: 0,
  came_from: 'hub.example.com/sample/open-8b',
  kept_at: '2026-12-25T09:00:00Z',
  checked_at: '2026-12-25T09:00:00Z',
  weights_digest: `sha256:${'2'.repeat(64)}`,
  file_count: 9,
  folder: '/sample/models/sample-open',
};
const load: ModelLoad = {
  id: 'job-1',
  model_id: 'sample-open',
  name: 'Sample Open 8B',
  kind: 'download',
  state: 'running',
  is_stopping: false,
  is_import: false,
  came_from: 'hub.example.com/sample/open-8b',
  done_bytes: 4_000_000_000,
  total_bytes: 16_000_000_000,
  bytes_per_second: 50_000_000,
  is_cut_off: false,
  seconds_left: 240,
  problem: null,
  started_at: '2026-12-25T09:00:00Z',
  ended_at: null,
};
const allowed: Candidate['decision'] = {
  allowed: true,
  code: 'allowed',
  model_id: 'sample-tiny',
  purpose: 'base',
  reason: 'The terms allow Sample Tiny as a base model.',
  next_step: '',
  terms_name: 'Sample-1.0',
  terms_version: '1.0',
  terms_url: 'https://example.com/terms',
  terms_read_on: '2026-12-25',
  approval_id: null,
  approved_by: null,
  approval_ends_on: null,
  unconfirmed_conditions: [],
  warnings: [],
  note: 'This is not legal advice.',
};
const candidate = {
  model_id: 'sample-tiny',
  name: 'Sample Tiny',
  use: 'chat',
  publisher: 'sample',
  repository: 'sample/tiny',
  revision: '3333333333333333333333333333333333333333',
  newest_revision: null,
  came_from: 'hub.example.com/sample/tiny',
  size_bytes: 20_000_000,
  needed_bytes: 21_000_000,
  free_bytes: 90_000_000_000,
  file_count: 8,
  left_out: [{ names: ['pytorch_model.bin'], reason: 'Not safetensors' }],
  licence: {
    name: 'Sample-1.0',
    licence_class: 'permissive',
    version: '1.0',
    url: 'https://example.com/terms',
    read_on: '2026-12-25',
    summary: 'A sample.',
    conditions: [],
  },
  licence_class: 'permissive',
  licence_note: 'The files name this licence.',
  architecture: 'SampleForCausalLM',
  context_length: 32_768,
  gaps: [],
  warnings: [],
  decision: allowed,
  needs_approval: false,
} as Candidate;
const noAccess = {
  code: 'catalogue.access_needed',
  detail: 'Sample Hub does not give this model to everybody.',
  next_step: 'Accept the terms on its page, then enter a token.',
};

afterEach(() => {
  cleanup();
  window.nx = undefined as never;
});

const parsed = (body: string | null) => JSON.parse(body ?? 'null');

function showFiles(files: ModelFiles, more: Answers = {}, shown: ModelDetails = model) {
  const request = playEngine({ 'GET /models/sample-open/files': () => [200, files], ...more });
  render(
    <MemoryRouter initialEntries={['/model']}>
      <Routes>
        <Route path="/model" element={<FilesCard model={shown} />} />
        <Route path="/catalogue" element={<p>The list</p>} />
      </Routes>
    </MemoryRouter>,
  );
  return request;
}

it('shows size, space and addresses before a download, and starts it only after a yes', async () => {
  const sent: unknown[] = [];
  showFiles(notHere, {
    'POST /models/sample-open/files/load': (body) => {
      sent.push(parsed(body));
      return [202, load];
    },
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Download' }));
  const dialog = within(await screen.findByRole('alertdialog', { hidden: true }));
  dialog.getByText('16 GB');
  dialog.getByText('90 GB');
  dialog.getByText('hub.example.com, *.files.example.com');
  dialog.getByText('sample/open-8b at Sample Hub');
  expect(sent).toHaveLength(0);
  fireEvent.click(dialog.getByRole('button', { name: 'Allow and download', hidden: true }));
  await waitFor(() => expect(sent).toEqual([{ allow: true }]));
});

it('says before the start that the disk is too small', async () => {
  showFiles({ ...notHere, free_bytes: 5_000_000_000 });
  fireEvent.click(await screen.findByRole('button', { name: 'Download' }));
  const dialog = within(await screen.findByRole('alertdialog', { hidden: true }));
  dialog.getByText('There is not enough space');
  dialog.getByText(/The app needs 17 GB/);
});

it('says that the connection is away, and not how long it takes', async () => {
  const away = { ...load, bytes_per_second: null, seconds_left: null, is_cut_off: true };
  showFiles({ ...notHere, state: 'loading', load: away });
  await screen.findByText('4 GB of 16 GB, the connection is away, the app tries again by itself');
});

it('shows a running download and pauses it', async () => {
  const steps: string[] = [];
  showFiles(
    { ...notHere, state: 'loading', load },
    {
      'POST /loads/job-1/pause': () => {
        steps.push('pause');
        return [202, { ...load, is_stopping: true }];
      },
    },
  );
  await screen.findByText('Being loaded');
  screen.getByText('4 GB of 16 GB, 50 MB a second, about 4 min left');
  fireEvent.click(screen.getByRole('button', { name: 'Pause “Sample Open 8B”' }));
  await waitFor(() => expect(steps).toEqual(['pause']));
});

it('explains why a download stopped, and asks for a token when the publisher wants one', async () => {
  const tokens: unknown[] = [];
  showFiles(
    {
      ...notHere,
      state: 'failed',
      problem: noAccess,
      load: { ...load, state: 'failed', problem: noAccess },
    },
    {
      'PUT /addresses/hugging-face/token': (body) => {
        tokens.push(parsed(body));
        return [200, { ...hub, has_token: true }];
      },
    },
  );
  await screen.findByText(noAccess.detail);
  screen.getByText(noAccess.next_step);
  screen.getByRole('button', { name: 'Continue “Sample Open 8B”' });
  fireEvent.click(screen.getByRole('button', { name: 'Enter a token' }));
  const field = screen.getByLabelText('Token');
  expect(field.getAttribute('type')).toBe('password');
  fireEvent.change(field, { target: { value: ' sample-token ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save token', hidden: true }));
  await waitFor(() => expect(tokens).toEqual([{ token: 'sample-token', session_only: false }]));
});

it('shows a changed file and offers to load the model again', async () => {
  showFiles({
    ...here,
    state: 'damaged',
    missing_bytes: 5_000_000_000,
    problem: {
      code: 'catalogue.files_changed',
      detail: 'A file of Sample Open 8B was changed.',
      next_step: 'Load the model again.',
    },
  });
  await screen.findByText('Files were changed');
  screen.getByText('A file of Sample Open 8B was changed.');
  screen.getByRole('button', { name: 'Load it again' });
});

it('names what is missing for training and takes the files from the user', async () => {
  const paths: unknown[] = [];
  showFiles(
    { ...here, gaps: ['chat_template'] },
    {
      'POST /models/sample-open/files/add': (body) => {
        paths.push(parsed(body));
        return [200, { gaps: [] }];
      },
    },
  );
  await screen.findByText('This model cannot be trained yet, because the chat template is missing');
  fireEvent.click(screen.getByRole('button', { name: 'Add the missing files' }));
  fireEvent.change(screen.getByLabelText('Folder or file'), {
    target: { value: '/sample/chat_template.jinja' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Add the files', hidden: true }));
  await waitFor(() => expect(paths).toEqual([{ path: '/sample/chat_template.jinja' }]));
});

it('tells about a newer version and stays with the old one', async () => {
  showFiles(here, {
    'POST /models/sample-open/files/newest': () => [
      200,
      {
        is_newer: true,
        revision: '4444444444444444444444444444444444444444',
        fixed_revision: model.revision,
        url: 'https://hub.example.com/sample/open-8b/commits',
      },
    ],
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Look for a newer version' }));
  const notice = await screen.findByText('The publisher shows a newer version');
  expect(notice.closest('.nx-notice, [role]')?.textContent).toContain('444444444444');
  screen.getByText(/so that your runs keep their meaning/);
});

it('says when files stay on the disk because another workspace uses them', async () => {
  showFiles(here, {
    'DELETE /models/sample-open/files': () => [200, { files_are_gone: false }],
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Delete the files' }));
  const dialog = within(await screen.findByRole('alertdialog', { hidden: true }));
  fireEvent.click(dialog.getByRole('button', { name: 'Delete the files', hidden: true }));
  await screen.findByText('Another workspace still uses the files, so they stay on the disk.');
});

it('keeps a model that is in use, and goes to the list once one is removed', async () => {
  let inUse = true;
  showFiles(
    here,
    {
      'DELETE /models/sample-open': () =>
        inUse
          ? [409, { code: 'catalogue.in_use', detail: 'A model line uses it.', next_step: 'Wait.' }]
          : [200, { files_are_gone: true }],
    },
    { ...model, kind: 'imported' },
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Remove from the catalogue' }));
  const dialog = within(await screen.findByRole('alertdialog', { hidden: true }));
  const remove = dialog.getByRole('button', { name: 'Remove the model', hidden: true });
  fireEvent.click(remove);
  await dialog.findByText('A model line uses it.');
  inUse = false;
  fireEvent.click(remove);
  await screen.findByText('The list');
});

function showImport(more: Answers) {
  const request = playEngine({
    'GET /addresses': () => [200, [hub]],
    'GET /loads': () => [200, []],
    ...more,
  });
  render(
    <MemoryRouter>
      <ImportScreen />
    </MemoryRouter>,
  );
  return request;
}

async function lookAt(repository: string) {
  fireEvent.change(await screen.findByRole('textbox', { name: 'Model' }), {
    target: { value: repository },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Allow and look' }));
}

it('reads the owner and the model from what a person pastes', () => {
  expect(repositoryOf(' owner/model ')).toBe('owner/model');
  expect(repositoryOf('https://huggingface.co/owner/model/tree/main')).toBe('owner/model');
  expect(repositoryOf('https://huggingface.co/owner/model')).toBe('owner/model');
});

it('looks at a model first and imports exactly the version that was shown', async () => {
  const looks: unknown[] = [];
  const imports: unknown[] = [];
  showImport({
    'POST /import/look': (body) => {
      looks.push(parsed(body));
      return [200, candidate];
    },
    'POST /import': (body) => {
      imports.push(parsed(body));
      return [202, { ...load, is_import: true }];
    },
  });
  await lookAt('https://hub.example.com/sample/tiny');
  await screen.findByRole('heading', { name: 'Sample Tiny' });
  expect(looks).toEqual([
    { allow: true, address_id: 'hugging-face', repository: 'sample/tiny', revision: null },
  ]);
  screen.getByText('333333333333');
  screen.getByText(/Not safetensors: pytorch_model.bin/);
  // What was typed is still there, so that a typing error is quick to repair.
  expect(screen.getByRole<HTMLInputElement>('textbox', { name: 'Model' }).value).toContain('tiny');
  fireEvent.click(screen.getByRole('button', { name: 'Import the model' }));
  await waitFor(() => expect(imports).toHaveLength(1));
  expect(imports[0]).toMatchObject({ repository: 'sample/tiny', revision: candidate.revision });
});

it('does not import an unknown licence until a named person approved it', async () => {
  const imports: { approved_by: string | null }[] = [];
  showImport({
    'POST /import/look': () => [
      200,
      { ...candidate, licence_class: 'restricted', needs_approval: true },
    ],
    'POST /import': (body) => {
      imports.push(parsed(body));
      return [202, { ...load, is_import: true }];
    },
  });
  await lookAt('sample/tiny');
  await screen.findByText('The app does not know this licence');
  fireEvent.click(screen.getByRole('button', { name: 'Import the model' }));
  await screen.findByText('Enter who approved the licence.');
  expect(imports).toHaveLength(0);
  fireEvent.change(screen.getByLabelText('Who approved this licence?'), {
    target: { value: 'Sample Counsel' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Import the model' }));
  await waitFor(() => expect(imports[0]?.approved_by).toBe('Sample Counsel'));
});

it('asks for the licence when the files name none', async () => {
  const looks: { licence_name?: string }[] = [];
  showImport({
    'POST /import/look': (body) => {
      looks.push(parsed(body));
      return looks.length > 1
        ? [200, { ...candidate, needs_approval: true }]
        : [
            200,
            {
              ...candidate,
              licence: null,
              licence_class: 'unknown',
              decision: { ...allowed, allowed: false, code: 'unknown_terms' },
            },
          ];
    },
  });
  await lookAt('sample/tiny');
  await screen.findByText('The files name no licence');
  screen.getByText('Not known, so it is refused');
  expect(screen.queryByRole('button', { name: 'Import the model' })).toBeNull();
  fireEvent.change(screen.getByLabelText('Licence of the model'), {
    target: { value: 'Our contract' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Use this licence' }));
  await screen.findByRole('button', { name: 'Import the model' });
  expect(looks[1]?.licence_name).toBe('Our contract');
});

it('refuses a model that a rule blocks, and says who can change that', async () => {
  showImport({
    'POST /import/look': () => [
      200,
      {
        ...candidate,
        decision: {
          ...allowed,
          allowed: false,
          code: 'blocked_by_rule',
          reason: 'A rule of your company blocks Sample Tiny.',
          next_step: 'Ask an admin to change the rule.',
        },
      },
    ],
  });
  await lookAt('sample/tiny');
  await screen.findByText('A rule of your company blocks Sample Tiny.');
  screen.getByText('Ask an admin to change the rule.');
  expect(screen.queryByRole('button', { name: 'Import the model' })).toBeNull();
});

it('shows why a repository is refused, with the next step', async () => {
  showImport({
    'POST /import/look': () => [
      422,
      {
        code: 'catalogue.no_safetensors',
        detail: 'This model has no safetensors weights.',
        next_step: 'Choose a version with safetensors files.',
      },
    ],
  });
  await lookAt('sample/tiny');
  await screen.findByText('This model has no safetensors weights.');
  screen.getByText('Choose a version with safetensors files.');
});

it('leads to the token when a publisher asks for access', async () => {
  showImport({ 'POST /import/look': () => [403, noAccess] });
  await lookAt('sample/tiny');
  await screen.findByText(noAccess.detail);
  fireEvent.click(screen.getByRole('button', { name: 'Enter a token' }));
  screen.getByText(/accept them/);
});

it('offers no other address when the organisation has set one', async () => {
  const its = { ...hub, id: 'organisation', name: 'Your organisation', is_allowed: true };
  showImport({ 'GET /addresses': () => [200, [{ ...its, set_by_organisation: true }]] });
  await screen.findByText('Set by your organisation. Models can come from no other address.');
  expect(screen.queryByRole('button', { name: 'Add a server' })).toBeNull();
  const places = within(screen.getByLabelText('Place')).getAllByRole('option');
  expect(places.map((it) => it.textContent)).toEqual([
    'Your organisation',
    'A folder on this computer',
  ]);
});

it('offers only a folder when the organisation allows no address', async () => {
  showImport({ 'GET /addresses': () => [200, []] });
  await screen.findByText(/Your organisation has set that models come from no address/);
  expect(screen.queryByRole('button', { name: 'Add a server' })).toBeNull();
  screen.getByLabelText('Folder');
  expect(screen.queryByLabelText('Model')).toBeNull();
});

it('adds a private server and marks it as inside the own network', async () => {
  const added: unknown[] = [];
  showImport({
    'POST /addresses': (body) => {
      added.push(parsed(body));
      return [201, { ...hub, id: 'ours', name: 'Our mirror', can_be_removed: true }];
    },
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Add a server' }));
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Our mirror' } });
  fireEvent.change(screen.getByLabelText('Address'), { target: { value: 'models.example.com' } });
  const save = screen.getByRole('button', { name: 'Allow and add', hidden: true });
  fireEvent.click(save);
  await screen.findByText('Enter an address that begins with https://.');
  fireEvent.change(screen.getByLabelText('Address'), {
    target: { value: 'https://models.example.com/hf' },
  });
  fireEvent.click(save);
  await waitFor(() =>
    expect(added).toEqual([
      { name: 'Our mirror', url: 'https://models.example.com/hf', is_internal: true },
    ]),
  );
});
