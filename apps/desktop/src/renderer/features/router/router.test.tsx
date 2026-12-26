import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { AgentsScreen } from './AgentsScreen';
import { ModelsScreen } from './ModelsScreen';
import { EMPTY_POLICY } from './policy';
import type { Agent, Gateway, Model } from './words';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

type Answer = [status: number, body: unknown];

/** Play the engine. The key is the method and the path without the query. */
function playEngine(answers: Record<string, (body: string | null) => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const plain = path.split('?')[0]?.replace('/api/v1/router', '');
    const [status, value] = answers[`${method} ${plain}`]?.(body) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

function open(Screen: typeof AgentsScreen, query = 'project=p1') {
  const props: ScreenProps = { params: {}, query: new URLSearchParams(query) };
  render(
    <MemoryRouter>
      <Screen {...props} />
    </MemoryRouter>,
  );
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const running: Gateway = {
  state: 'running',
  address: 'http://127.0.0.1:17860',
  reason: 'The gateway answers on this computer.',
  next_step: null,
  network_access: false,
  added_ms_p50: 1.3,
  added_ms_p95: 2.26,
  measured_requests: 1000,
  waiting_entries: 0,
  lost_entries: 0,
  paused_models: [],
};
const agent: Agent = {
  agent: {
    id: 'a1',
    name: 'Sample: Claims agent',
    project_id: 'p1',
    address: 'http://127.0.0.1:17860/agents/sample-claims/v1',
    created_at: '2026-12-25T09:00:00Z',
    archived_at: null,
    details: {},
  },
  model: 'line:l1',
  model_name: 'Sample: Claims triage v3',
  model_problem: null,
  data_class: null,
  region: null,
  user_group: null,
  speaks_for: null,
  keys: [],
};
const key = {
  id: 'k1',
  agent_id: 'a1',
  ending: 'wxyz',
  is_test: false,
  tasks: null,
  requests_per_minute: null,
  tokens_per_minute: null,
  expensive_per_hour: null,
  replaces: null,
  last_used_at: null,
  created_at: '2026-12-25T09:00:00Z',
  expires_at: null,
  revoked_at: null,
};
const policy = {
  ...EMPTY_POLICY,
  tasks: [{ name: 'Claims triage', line_id: 'l1' }],
  data_classes: ['personal'],
};
const choice = {
  model: 'line:l1',
  name: 'Sample: Claims triage v3',
  kind: 'tuned',
  ready: true,
  reason: null,
};
const model: Model = {
  target: {
    id: 't1',
    name: 'Sample: Frontier model',
    kind: 'frontier',
    model_id: 'sample-large',
    line_id: null,
    version_id: null,
    region: null,
    price_path: null,
    ready: false,
    not_ready_reason: 'Nobody allowed this address.',
  },
  base_url: 'https://models.example/v1',
  upstream_model: 'sample-large',
  has_key: true,
  pause: null,
  warnings: [],
};

it('shows the time that the gateway adds apart from the time of the model', async () => {
  playEngine({ 'GET /gateway': () => [200, running], 'GET /agents': () => [200, []] });
  open(AgentsScreen);
  await screen.findByText('Running');
  expect(screen.getByText(/2.3 ms/).textContent).toContain('for 95 of 100 requests');
  screen.getByText('Below the limit of 100 ms');
  screen.getByText('Only programs on this computer');
  screen.getByText('No agent yet');
});

it('says what to do when another program has the port', async () => {
  const taken = {
    ...running,
    state: 'port_taken',
    reason: 'Another program uses the port 17860.',
    next_step: 'Close that program, or choose another port here.',
    added_ms_p95: null,
  };
  playEngine({ 'GET /gateway': () => [200, taken], 'GET /agents': () => [200, []] });
  open(AgentsScreen);
  await screen.findByText('Port taken');
  screen.getByText('Another program uses the port 17860.');
  screen.getByText('Close that program, or choose another port here.');
  screen.getByText('Not measured yet');
});

it('warns before the port changes, because the agents have the address stored', async () => {
  const request = playEngine({
    'GET /gateway': () => [200, running],
    'PUT /gateway': () => [200, running],
    'GET /agents': () => [200, []],
  });
  open(AgentsScreen);
  await screen.findByText('Running');
  fireEvent.click(screen.getByRole('button', { name: 'Change port and access' }));
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).queryByText(/old address stored/)).toBeNull();
  fireEvent.change(within(dialog).getByLabelText('Port'), { target: { value: '80' } });
  within(dialog).getByText(/old address stored/);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  await within(dialog).findByText('Enter a number from 1024 to 65535.');
  fireEvent.change(within(dialog).getByLabelText('Port'), { target: { value: '18000' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith({
      method: 'PUT',
      path: '/api/v1/router/gateway',
      body: JSON.stringify({ port: 18000, network_access: false }),
    }),
  );
});

it('adds an agent, opens it, and shows a new key once', async () => {
  const agents: Agent[] = [];
  const request = playEngine({
    'GET /gateway': () => [200, running],
    'GET /agents': () => [200, agents],
    'GET /choices': () => [200, [choice]],
    'GET /policy': () => [200, { active: { version: { policy } } }],
    'POST /agents': () => {
      agents.push(agent);
      return [201, agent];
    },
    'POST /agents/a1/keys': () => {
      agents[0] = { ...agent, keys: [key] };
      return [201, { info: key, key: 'nx-sample-key-wxyz' }];
    },
  });
  open(AgentsScreen);
  await screen.findByText('No agent yet');
  fireEvent.click(screen.getByRole('button', { name: 'Add an agent' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Add the agent' }));
  await screen.findByText('Enter a name.');
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sample: Claims agent' } });
  fireEvent.change(screen.getByLabelText('Usual model'), { target: { value: 'line:l1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add the agent' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Make a key' }));
  fireEvent.click(await screen.findByLabelText('Claims triage'));
  fireEvent.click(screen.getByRole('button', { name: 'Make the key' }));
  await screen.findByText('nx-sample-key-wxyz');
  await screen.findByText('…wxyz');
  const path = '/api/v1/router/agents/a1/keys';
  const body = request.mock.calls.find(([call]) => call.path === path)?.[0].body;
  expect(JSON.parse(body ?? '{}')).toEqual({
    tasks: ['Claims triage'],
    expires_at: null,
    requests_per_minute: null,
    tokens_per_minute: null,
    expensive_per_hour: null,
  });
  fireEvent.click(screen.getByRole('button', { name: 'I have stored it' }));
  expect(screen.queryByText('nx-sample-key-wxyz')).toBeNull();
});

it('makes an agent a gateway, and says what it has to send', async () => {
  const front: Agent = { ...agent, speaks_for: 'all' };
  const agents = [agent];
  const request = playEngine({
    'GET /gateway': () => [200, running],
    'GET /agents': () => [200, agents],
    'GET /agents/a1/key-use': () => [200, []],
    'GET /choices': () => [200, [choice]],
    'GET /policy': () => [200, { active: { version: { policy } } }],
    'PUT /agents/a1': () => {
      agents[0] = front;
      return [200, front];
    },
  });
  open(AgentsScreen);
  fireEvent.click(await screen.findByText('Sample: Claims agent'));
  const field = await screen.findByLabelText('What this is');
  expect(screen.queryByText(/^x-nx-signature/)).toBeNull();
  fireEvent.change(field, { target: { value: 'all' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await screen.findByText('This is a gateway. It names the agent of each request.');
  screen.getByText(/^x-nx-signature/);
  const sent = request.mock.calls.find(([call]) => call.method === 'PUT')?.[0].body;
  expect(JSON.parse(sent ?? '{}')).toMatchObject({ speaks_for: 'all' });
});

it('says why no agent can be added without a project', async () => {
  playEngine({ 'GET /gateway': () => [200, running], 'GET /agents': () => [200, [agent]] });
  open(AgentsScreen, '');
  await screen.findByText('Sample: Claims agent');
  screen.getByText(/Open a project first/);
});

it('says in words why a model gets no requests', async () => {
  playEngine({ 'GET /targets': () => [200, [model]] });
  open(ModelsScreen);
  await screen.findByText('Nobody allowed this address.');
  screen.getByText('Not known');
});

it('says where a copy of a version runs, and leaves changes to the screen for that', async () => {
  const its = { kind: 'tuned' as const, line_id: 'l1', version_id: 'v3', ready: true };
  const version = { ...model.target, ...its, id: 'v3', name: 'Sample: v3', region: 'local' };
  const copy = {
    ...version,
    id: 'copy:c1',
    name: 'Sample: v3 at “Frankfurt”',
    region: 'eu-central-1',
    price_path: 'own_gpu:aws-sagemaker:eu-central-1',
  };
  const rows = [version, copy].map((target) => ({ ...model, target, base_url: null }));
  playEngine({ 'GET /targets': () => [200, rows] });
  open(ModelsScreen);
  await screen.findByText('Runs in the app');
  screen.getByText('This computer');
  screen.getByText('eu-central-1');
  const link = screen.getByRole('link', { name: 'See “Other places”' });
  expect(link.getAttribute('href')).toBe('/serving/outside');
  expect(screen.queryByRole('button', { name: 'Remove' })).toBeNull();
});

it('shows what to know about the terms beside a model that goes on', async () => {
  const warning = 'Sample: The terms changed on 2026-12-01. This was there before, so it goes on.';
  const ready = { ...model, target: { ...model.target, ready: true }, warnings: [warning] };
  playEngine({ 'GET /targets': () => [200, [ready]] });
  open(ModelsScreen);
  await screen.findByText('Look at its terms');
  screen.getByText('Ready');
  screen.getByText(warning);
  const link = screen.getByRole('link', { name: /in the catalogue/ });
  expect(link.getAttribute('href')).toBe('/catalogue/models/sample-large');
});

it('says that a model is paused, why, and when it is tried again', async () => {
  const pause = {
    target_id: 't1',
    error_code: 'router.model_unreachable',
    errors_in_a_row: 5,
    next_trial_at: new Date(Date.now() + 20_000).toISOString(),
  };
  const ready = { ...model, target: { ...model.target, ready: true }, pause };
  playEngine({ 'GET /targets': () => [200, [ready]] });
  open(ModelsScreen);
  await screen.findByText('Paused after 5 errors in a row');
  const why = screen.getByText(/^The gateway could not reach the model/).textContent;
  expect(why).toMatch(/Its requests go to the next model. One request tries it again in .*20/);
  cleanup();

  const state = { ...running, paused_models: [pause] };
  playEngine({ 'GET /gateway': () => [200, state], 'GET /agents': () => [200, []] });
  open(AgentsScreen);
  await screen.findByText('One model is paused');
});

it('keeps the stored key of a service when the field stays empty', async () => {
  const request = playEngine({
    'GET /targets': () => [200, [model]],
    'PUT /targets/t1': () => [200, model],
  });
  open(ModelsScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
  await screen.findByText(/Leave this empty to keep it/);
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Sample: New name' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => {
    const sent = request.mock.calls.find(([call]) => call.method === 'PUT')?.[0].body;
    expect(JSON.parse(sent ?? '{}')).toMatchObject({ name: 'Sample: New name', api_key: null });
  });
});

it('leads to the decision before requests go to another model or address', async () => {
  const wait: Answer = [
    409,
    { code: 'registry.gate_open', detail: 'Sample: Ask first.', next_step: 'Decide.' },
  ];
  playEngine({
    'GET /targets': () => [200, [model]],
    'PUT /targets/t1': () => wait,
    'GET /gateway': () => [200, running],
    'GET /agents': () => [200, [agent]],
    'GET /choices': () => [200, [choice]],
    'GET /policy': () => [200, { active: { version: { policy } } }],
    'PUT /agents/a1': () => wait,
  });
  open(ModelsScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Change' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Save' }));
  const link = await screen.findByRole('link', { name: 'Open “Decisions”' });
  expect(link.getAttribute('href')).toBe('/registry/gates');
  expect(screen.getByLabelText('Address of the service')).toBeTruthy();
  cleanup();

  open(AgentsScreen);
  fireEvent.click(await screen.findByText('Sample: Claims agent'));
  fireEvent.click(await screen.findByRole('button', { name: 'Save' }));
  await screen.findByRole('link', { name: 'Open “Decisions”' });
  screen.getByText(/Sample: Ask first\./);
});

it('shows the reason and the next step when the engine refuses', async () => {
  playEngine({
    'GET /targets': () => [
      503,
      {
        title: 'Not available',
        status: 503,
        code: 'core.workspace_not_open',
        detail: 'No workspace is open.',
        next_step: 'Open a workspace.',
      },
    ],
  });
  open(ModelsScreen);
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('Open a workspace.');
});
