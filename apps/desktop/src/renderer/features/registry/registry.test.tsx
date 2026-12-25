import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { KeysScreen } from './KeysScreen';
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
  status: 'candidate',
  traffic_percent: 0,
  origin: 'run',
  base_name: 'Tiny model',
  method: 'sft_qlora',
  owner_name: 'Dana',
  registered_at: '2026-12-25T09:00:00Z',
  health: 'ok',
  health_reason: null,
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
  serve_next_step: 'Start a test run.',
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

function show(what: 'list' | 'keys' | 'version') {
  const params = { id: ID };
  const query = new URLSearchParams();
  render(
    <MemoryRouter>
      {what === 'list' && <VersionsScreen />}
      {what === 'keys' && <KeysScreen />}
      {what === 'version' && <VersionScreen params={params} query={query} />}
    </MemoryRouter>,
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

it('shows what a version is made of, and a dataset that is gone', async () => {
  playEngine({ [`GET /versions/${ID}`]: [200, detail] });
  show('version');
  await screen.findByRole('heading', { name: 'Claims triage, v3' });
  expect(screen.getByText(/Claims, version 2; d2 \(not found any more\)/)).toBeTruthy();
  expect(screen.getByText('Fine-tuning with QLoRA')).toBeTruthy();
  expect(screen.getByText('It was never tested.')).toBeTruthy();
  expect(screen.getByText('Signed by this workspace')).toBeTruthy();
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
