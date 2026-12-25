import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { OpenPathsContext } from '../../app/open-paths';
import { KeysScreen } from './KeysScreen';
import { TraceScreen } from './TraceScreen';
import { VersionScreen } from './VersionScreen';
import { VersionsScreen } from './VersionsScreen';

type Detail = Schemas['VersionDetail'];
type Answer = [status: number, body: unknown];

const ID = '01900000-0000-7000-8000-000000000301';

const detail: Detail = {
  id: ID,
  name: 'v3',
  number: 3,
  line_id: '01900000-0000-7000-8000-000000000011',
  line_name: 'Claims triage',
  project_id: '01900000-0000-7000-8000-000000000001',
  is_practice: false,
  status: 'candidate',
  traffic_percent: 0,
  origin: 'run',
  base_name: 'Tiny model',
  method: 'sft_qlora',
  owner_name: 'Dana',
  registered_at: '2026-12-25T09:00:00Z',
  health: 'ok',
  health_reason: null,
  held: null,
  scores: [],
  run_id: 'run-3',
  revision: 7,
  base: {
    model_id: 'tiny',
    name: 'Tiny model',
    revision: 'abcdef0123456789',
    digest: 'a'.repeat(64),
    licence: 'Apache-2.0',
  },
  datasets: [
    {
      dataset_version_id: 'd1',
      name: 'Claims, version 2',
      digest: 'b'.repeat(64),
      role: 'training',
    },
    { dataset_version_id: 'd2', name: null, digest: 'c'.repeat(64), role: 'training' },
  ],
  teachers: [],
  files: [
    {
      name: 'adapter_model.safetensors',
      digest: 'd'.repeat(64),
      size_bytes: '1000000',
      role: 'adapter',
    },
  ],
  settings: { rank: 16 },
  precision: '4bit',
  trained_at: null,
  parent_version_id: null,
  note: null,
  is_adapter: true,
  status_changed_at: '2026-12-25T09:00:00Z',
  can_serve: false,
  serve_reasons: ['It was never tested.'],
  audience_reasons: [],
  audience_next_step: null,
  serve_next_step: 'Start a test run.',
  decisions: [],
  signature: {
    state: 'signed',
    signed_by: 'this_workspace',
    key_id: 'k',
    fingerprint: '1111-2222',
    signed_at: '2026-12-25T09:00:00Z',
    reason: 'Signed after its run.',
  },
  actions: [
    { status: 'candidate', allowed: false, reason: 'It is one already.', next_step: 'Nothing.' },
    { status: 'retired', allowed: true, reason: null, next_step: null },
  ],
  history: [],
};

/** Play the engine: answer each "METHOD /path" with what `answers` holds for it. */
function playEngine(answers: Record<string, Answer | (() => Answer)>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1/registry', '').split('?');
    const found = answers[`${method} ${address}`] ?? [404, {}];
    const [status, body] = typeof found === 'function' ? found() : found;
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as Bridge;
  return request;
}

function show(
  what: 'list' | 'keys' | 'version' | 'trace',
  address = '',
  /** Screens of other modules that this app has. */
  others: readonly string[] = [],
) {
  const params = { id: ID };
  const query = new URLSearchParams(address);
  render(
    <OpenPathsContext value={new Set(others)}>
      <MemoryRouter>
        {what === 'list' && <VersionsScreen query={query} />}
        {what === 'keys' && <KeysScreen />}
        {what === 'trace' && <TraceScreen params={{}} query={query} />}
        {what === 'version' && <VersionScreen params={params} query={query} />}
      </MemoryRouter>
    </OpenPathsContext>,
  );
}

const sent = (request: ReturnType<typeof playEngine>, address: string) =>
  request.mock.calls
    .map(([call]) => call)
    .filter((call) => call.method === 'POST' && call.path.endsWith(address))
    .map((call) => JSON.parse(call.body ?? '{}'));

// jsdom has no `showModal`. The browser tests use the real one.
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function showModal() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('hides shadow, which is not used before release 2, and offers the other states', async () => {
  playEngine({
    'GET /lines': [200, []],
    'GET /versions': [200, { items: [], next_cursor: null }],
  });
  show('list');
  await screen.findByText('No model versions yet');
  const states = within(screen.getByLabelText('State')).getAllByRole('option');
  expect(states.map((it) => it.textContent)).toEqual([
    'All states',
    'Candidate',
    'Canary',
    'Live',
    'Rollback target',
    'Retired',
  ]);
});

it('asks the engine for the chosen line and state', async () => {
  const request = playEngine({
    'GET /lines': [200, [{ id: detail.line_id, name: 'Claims triage' }]],
    'GET /versions': [200, { items: [], next_cursor: null }],
  });
  show('list');
  await screen.findByRole('option', { name: 'Claims triage' });
  fireEvent.change(screen.getByLabelText('Model line'), { target: { value: detail.line_id } });
  fireEvent.change(screen.getByLabelText('State'), { target: { value: 'live' } });
  await screen.findByText('No version matches');
  const last = request.mock.calls.map(([call]) => call.path).findLast((it) => it.includes('?'));
  expect(last).toContain(`line_id=${detail.line_id}`);
  expect(last).toContain('status=live');
});

it('opens with the model line of the link, also when it has no version yet', async () => {
  const request = playEngine({
    'GET /lines': [200, []],
    'GET /versions': [200, { items: [], next_cursor: null }],
  });
  show('list', 'line=claims');
  expect(await screen.findByText('No version matches')).toBeTruthy();
  expect(screen.getByRole('option', { name: 'The line of the link', selected: true })).toBeTruthy();
  const asked = request.mock.calls.map(([call]) => call.path).filter((it) => /versions/.test(it));
  expect(asked.every((it) => it.includes('line_id=claims'))).toBe(true);
});

it('marks a version of the practice project', async () => {
  playEngine({ [`GET /versions/${ID}`]: [200, { ...detail, is_practice: true }] });
  show('version');
  expect(await screen.findByText('Practice, made up')).toBeTruthy();
});

it('shows what a version is made of, and a dataset that is gone', async () => {
  playEngine({ [`GET /versions/${ID}`]: [200, detail] });
  show('version');
  await screen.findByRole('heading', { name: 'Claims triage, v3' });
  expect(screen.getByRole('link', { name: 'Claims, version 2' })).toBeTruthy();
  expect(screen.getByText(/d2 \(not found any more\)/)).toBeTruthy();
  expect(screen.getByText('Fine-tuning with QLoRA')).toBeTruthy();
  expect(screen.getByText('It was never tested.')).toBeTruthy();
  expect(screen.getByText('Signed by this workspace')).toBeTruthy();
});

it('leads to the smaller builds only when the app has that screen and the files are there', async () => {
  const builds = ['/serving/builds/:versionId'];
  const link = () => screen.queryByRole('link', { name: 'Smaller builds' });
  playEngine({ [`GET /versions/${ID}`]: [200, detail] });
  show('version', '', builds);
  await screen.findByRole('heading', { name: 'Claims triage, v3' });
  expect(link()?.getAttribute('href')).toBe(`/serving/builds/${ID}`);
  cleanup();

  show('version');
  await screen.findByRole('heading', { name: 'Claims triage, v3' });
  expect(link()).toBeNull();
  cleanup();

  const unusable: Partial<Detail>[] = [{ status: 'retired' }, { health: 'deleted' }];
  for (const change of unusable) {
    playEngine({ [`GET /versions/${ID}`]: [200, { ...detail, ...change }] });
    show('version', '', builds);
    await screen.findByRole('heading', { name: 'Claims triage, v3' });
    expect(link()).toBeNull();
    cleanup();
  }
});

it('says of a build which version it comes from', async () => {
  const build: Detail = {
    ...detail,
    origin: 'build',
    parent_version_id: 'v2',
    settings: { build_bits: 4 },
  };
  playEngine({ [`GET /versions/${ID}`]: [200, build] });
  show('version');
  await screen.findByText('A build of another version, with another number of bits');
  const parent = screen.getByRole('link', { name: 'The version before the build' });
  expect(parent.getAttribute('href')).toBe('/registry/versions/v2');
  screen.getByText('Settings of the build');
});

it('retires a version with a reason, and with the revision that was on the screen', async () => {
  const retired: Detail = { ...detail, status: 'retired', revision: 8 };
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, detail],
    [`POST /versions/${ID}/status`]: [200, retired],
  });
  show('version');
  fireEvent.click(await screen.findByRole('button', { name: 'Retire version' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Retire version' }));
  await within(dialog).findByText('Write a reason.');
  expect(sent(request, '/status')).toEqual([]);
  fireEvent.change(within(dialog).getByLabelText('Reason'), { target: { value: 'Too slow.' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Retire version' }));
  await screen.findByRole('button', { name: 'Make it a candidate again' });
  expect(sent(request, '/status')).toEqual([
    { status: 'retired', reason: 'Too slow.', expected_revision: 7 },
  ]);
});

it('holds a live version back, and lets it answer again', async () => {
  const live: Detail = { ...detail, status: 'live', traffic_percent: 100, can_serve: true };
  const held: Detail = {
    ...live,
    can_serve: false,
    serve_reasons: ['v3 is held back since 2026-12-25 09:00 UTC. Wrong amounts.'],
    held: { since: '2026-12-25T09:00:00Z', reason: 'Wrong amounts.', by: 'Local user' },
  };
  const answers = [held, live];
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, live],
    [`POST /versions/${ID}/hold`]: () => [200, answers.shift()],
  });
  show('version');
  for (const [open, reason] of [
    ['Hold it back', 'Wrong amounts.'],
    ['Let it answer again', 'Repaired.'],
  ] as const) {
    fireEvent.click(await screen.findByRole('button', { name: open }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByLabelText('Reason'), { target: { value: reason } });
    fireEvent.click(within(dialog).getByRole('button', { name: open }));
    if (open === 'Hold it back') await screen.findByText('Held back');
  }
  await screen.findByRole('button', { name: 'Hold it back' });
  expect(sent(request, '/hold')).toEqual([
    { is_held: true, reason: 'Wrong amounts.' },
    { is_held: false, reason: 'Repaired.' },
  ]);
});

it('says when people can ask a live version who may not see its documents', async () => {
  const says = 'The people in “Sales” can ask the model, and not all of them may see 1 document.';
  const live: Detail = {
    ...detail,
    status: 'live',
    traffic_percent: 100,
    can_serve: true,
    serve_reasons: [],
    audience_reasons: [says],
    audience_next_step: 'Open the dataset, and look at its audience.',
  };
  playEngine({ [`GET /versions/${ID}`]: [200, live] });
  show('version');
  await screen.findByText('Not everybody who can ask it may see what it learned from');
  screen.getByText(says);
  screen.getByText(/It stays in service until a person decides\. Open the dataset/);
});

it('says why a version with traffic cannot be retired', async () => {
  const live: Detail = {
    ...detail,
    status: 'live',
    traffic_percent: 100,
    actions: [
      {
        status: 'retired',
        allowed: false,
        reason: 'It still takes traffic.',
        next_step: 'Move its traffic first.',
      },
    ],
  };
  playEngine({ [`GET /versions/${ID}`]: [200, live] });
  show('version');
  await screen.findByText(/It still takes traffic\. Move its traffic first\./);
  fireEvent.click(screen.getByRole('button', { name: /Retire version/ }));
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('keeps the dialog open and shows the next step when the engine refuses', async () => {
  playEngine({
    [`GET /versions/${ID}`]: [200, detail],
    [`POST /versions/${ID}/status`]: [
      409,
      {
        title: 'Changed',
        status: 409,
        code: 'registry.status_conflict',
        detail: 'v3 was changed in the meantime.',
        next_step: 'Load the version again.',
      },
    ],
  });
  show('version');
  fireEvent.click(await screen.findByRole('button', { name: 'Retire version' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.change(within(dialog).getByLabelText('Reason'), { target: { value: 'Old.' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Retire version' }));
  await within(dialog).findByText(/changed in the meantime/);
  await within(dialog).findByText(/Load the version again\./);
});

it('names the damaged file', async () => {
  const damaged: Detail = {
    ...detail,
    health: 'damaged',
    health_reason: 'adapter_model.safetensors is changed.',
  };
  playEngine({
    [`GET /versions/${ID}`]: [200, detail],
    [`POST /versions/${ID}/check`]: [200, damaged],
  });
  show('version');
  fireEvent.click(await screen.findByRole('button', { name: 'Check the files' }));
  await screen.findByText('adapter_model.safetensors is changed.');
  expect(screen.getByText('Damaged')).toBeTruthy();
});

it('keeps the record of a version whose files were deleted', async () => {
  const gone: Detail = {
    ...detail,
    health: 'deleted',
    health_reason: 'Their time limit was over.',
  };
  playEngine({ [`GET /versions/${ID}`]: [200, gone] });
  show('version');
  await screen.findByText('Files deleted');
  screen.getByText(/Their time limit was over\. It can never be loaded again\./);
  expect(screen.queryByRole('button', { name: 'Check the files' })).toBeNull();
  expect(screen.queryByRole('link', { name: 'Export' })).toBeNull();
  screen.getByRole('link', { name: 'Model card' });
});

it('accepts an import only with a reason, and says that it is not signed by you', async () => {
  const waiting: Detail = { ...detail, origin: 'import', signature: { state: 'missing' } };
  const accepted: Detail = {
    ...detail,
    origin: 'import',
    signature: { ...detail.signature, signed_by: 'not_signed_by_you' },
  };
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, waiting],
    [`POST /versions/${ID}/accept`]: [200, accepted],
  });
  show('version');
  fireEvent.click(await screen.findByRole('button', { name: 'Accept with a reason' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.change(within(dialog).getByLabelText('Reason'), { target: { value: 'From Kim.' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Accept version' }));
  await screen.findByText(/Not signed by you/);
  expect(sent(request, '/accept')).toEqual([{ reason: 'From Kim.' }]);
});

const foreign = {
  id: 'f1',
  fingerprint: 'aaaa-bbbb',
  label: 'Came with an import',
  state: 'unknown',
  is_own: false,
  on_this_computer: false,
  created_at: '2026-12-25T09:00:00Z',
  decided_at: null,
  decided_by: null,
};

it('confirms the key of another workspace with a name and how it was checked', async () => {
  let state = 'unknown';
  const request = playEngine({
    'GET /keys': () => [200, [{ ...foreign, state }]],
    'POST /keys/f1/decision': () => {
      state = 'trusted';
      return [200, { ...foreign, state }];
    },
  });
  show('keys');
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm key' }));
  const dialog = await screen.findByRole('dialog');
  expect(dialog.textContent).toContain('aaaa-bbbb');
  fireEvent.change(within(dialog).getByLabelText('Whose key is it?'), {
    target: { value: 'Lyon office' },
  });
  fireEvent.change(within(dialog).getByLabelText('How did you check it?'), {
    target: { value: 'By phone.' },
  });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm key' }));
  await screen.findByText('Trusted');
  expect(sent(request, '/decision')).toEqual([
    { trust: true, reason: 'By phone.', label: 'Lyon office' },
  ]);
});

it('says that the key is missing after a move to a new computer', async () => {
  playEngine({ 'GET /keys': [200, [{ ...foreign, is_own: true, state: 'active' }]] });
  show('keys');
  await screen.findByText('The signing key is not on this computer');
  expect(screen.queryByRole('button', { name: 'Confirm key' })).toBeNull();
});

const node = (kind: string, id: string, more: object = {}) => ({
  kind,
  id,
  label: id,
  digest: null,
  object_version: null,
  deleted: false,
  screen_path: null,
  rows: null,
  ...more,
});

const trace: Schemas['TraceView'] = {
  root: node('version', ID, { label: 'v3' }) as Schemas['NodeView'],
  direction: 'backward',
  is_complete: true,
  groups: [
    { kind: 'row', count: 1_000_000 },
    { kind: 'chunk', count: 20_000 },
    { kind: 'document', count: 1 },
  ],
  nodes: [],
  edges: [],
  gaps: [],
  next_cursor: null,
};

it('shows a trace as groups first, then the list of the chosen group', async () => {
  const request = playEngine({ 'GET /trace': [200, trace] });
  show('trace', `kind=version&id=${ID}&direction=backward`);
  await screen.findByRole('heading', { name: 'Trace of v3' });
  expect(screen.getByRole('button', { name: /1,000,000\s*Rows/ })).toBeTruthy();
  // It opens with the documents, and asks only for them.
  await screen.findByRole('heading', { name: 'Documents' });
  fireEvent.click(screen.getByRole('button', { name: /20,000\s*Passages/ }));
  await screen.findByRole('heading', { name: 'Passages' });
  await vi.waitFor(() =>
    expect(request.mock.calls.at(-1)?.[0].path).toMatch(/only=chunk.*limit=|limit=.*only=chunk/),
  );
});

it('says what is missing when a link is broken, and where a trace ends for a good reason', async () => {
  const gaps = [
    { kind: 'dataset_version', id: 'd', reason: 'A dataset cannot be found.', is_error: true },
    { kind: 'dataset_version', id: 'e', reason: 'Imported without sources.', is_error: false },
  ] as const;
  playEngine({ 'GET /trace': [200, { ...trace, is_complete: false, gaps }] });
  show('trace', `kind=version&id=${ID}`);
  await screen.findByText('This trace is not complete');
  expect(screen.getByText('A dataset cannot be found.')).toBeTruthy();
  expect(screen.getByText('Where the trace ends')).toBeTruthy();
});

it('says so when a document went into nothing', async () => {
  const empty = { ...trace, root: node('document', 'd1'), direction: 'forward', groups: [] };
  playEngine({ 'GET /trace': [200, empty] });
  show('trace', 'kind=document&id=d1&direction=forward');
  await screen.findByText('It went into nothing');
});

it('says so when the text of a passage is gone, and keeps the way on', async () => {
  const chunk = node('chunk', 'c1', { label: 'Guide.pdf, page 2' });
  const gone = {
    code: 'curation.chunk_not_found',
    detail: 'There is no chunk with the ID c1.',
    next_step: 'List the chunks.',
  };
  playEngine({
    'GET /trace/passages/c1': [404, gone],
    'GET /trace': [200, { ...trace, groups: [{ kind: 'chunk', count: 1 }], nodes: [chunk] }],
  });
  show('trace', `kind=version&id=${ID}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Read the passage' }));
  await screen.findByText('The text of this passage is no longer in the app');
  expect(screen.getByText(/It was Guide.pdf, page 2/)).toBeTruthy();
  expect(screen.getByRole('link', { name: 'What this passage went into' })).toBeTruthy();
});
