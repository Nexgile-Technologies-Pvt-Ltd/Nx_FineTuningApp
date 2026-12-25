import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { UnsavedProvider, useUnsavedRegistry } from '@nexgile/ui';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { DraftScreen } from './DraftScreen';
import { PolicyScreen } from './PolicyScreen';
import { EMPTY_POLICY, type Overview, type Policy, type Review, type VersionView } from './policy';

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

const sent = (request: ReturnType<typeof playEngine>, method: string, path: string) =>
  request.mock.calls
    .map(([call]) => call)
    .filter((call) => call.method === method && call.path === `/api/v1/router${path}`)
    .map((call) => JSON.parse(call.body ?? 'null'));

function open(Screen: typeof PolicyScreen) {
  function Place() {
    const { registry, hasUnsaved } = useUnsavedRegistry();
    const { pathname } = useLocation();
    // The app asks a question when somebody leaves a screen with unsaved changes.
    return (
      <UnsavedProvider registry={registry}>
        <Screen params={{}} query={new URLSearchParams('project=p1')} />
        <output>{hasUnsaved() ? `${pathname} with unsaved changes` : pathname}</output>
      </UnsavedProvider>
    );
  }
  render(
    <MemoryRouter>
      <Place />
    </MemoryRouter>,
  );
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const policy: Policy = {
  ...EMPTY_POLICY,
  tasks: [{ name: 'Claims triage', line_id: 'l1' }],
  data_classes: ['personal'],
  limits: [
    {
      id: 'limit-1',
      name: 'Personal data stays here',
      when: { agents: [], tasks: [], data_classes: ['personal'], regions: [], user_groups: [] },
      regions: [],
      kinds: null,
    },
  ],
  rules: [
    {
      id: 'rule-1',
      name: 'Claims',
      when: {
        agents: [],
        tasks: ['Claims triage'],
        data_classes: [],
        regions: [],
        user_groups: [],
      },
      models: ['line:l1'],
      choose: 'cheapest',
    },
    {
      id: 'rule-2',
      name: 'The rest',
      when: { agents: [], tasks: [], data_classes: [], regions: [], user_groups: [] },
      models: ['t1'],
      choose: 'cheapest',
    },
  ],
  fallback: { repeats: 1, start_seconds: 300, total_seconds: 1800 },
};
const words = {
  tasks: { 'Claims triage': 'tested by “Sample: Claims line”' },
  limits: { 'limit-1': 'For the data class “personal”: only on this computer.' },
  task_rules: {},
  rules: {
    'rule-1': 'The task “Claims triage” goes to “Sample: Claims line”.',
    'rule-2': 'Every request goes to “Sample: Open model”.',
  },
  fallback: 'A model that fails is asked again once.',
  hard_cases: { 'hard-1': 'For every task, hard cases go to “Sample: Frontier”.' },
  conversation: 'A conversation stays with its model for 60 minutes.',
};
function versionOf(number: number, more: Partial<VersionView['version']> = {}): VersionView {
  return {
    version: {
      id: `v${number}`,
      number,
      policy,
      author: 'Local user',
      reason: `Sample reason ${number}`,
      based_on: null,
      created_at: '2026-12-25T09:00:00Z',
      digest: 'sample',
      is_active: false,
      activated_at: '2026-12-25T09:00:00Z',
      activated_by: 'Local user',
      activation_reason: `Sample reason ${number}`,
      ...more,
    },
    words,
    problem: null,
  };
}
const overview: Overview = {
  active: versionOf(3, { is_active: true }),
  previous: versionOf(1),
  draft: null,
  traffic: { requests: 340, unknown_task: 12, no_task: 40 },
};
const draft = {
  draft: {
    policy,
    based_on: 'v3',
    revision: 4,
    author: 'Local user',
    updated_at: '2026-12-25T09:00:00Z',
  },
  words,
};
const review: Review = {
  revision: 4,
  findings: [],
  against_active: {
    changes: [{ part: 'rule', text: 'New rule “Claims”.' }],
    moves: [
      {
        task: 'Claims triage',
        before: 'Sample: Frontier',
        after: 'Sample: Claims line v3',
        agent_ids: ['a1'],
        text: '“Claims triage” moves from “Sample: Frontier” to “Sample: Claims line v3”.',
      },
    ],
  },
  active_changed: null,
  can_activate: true,
};
const agents = [
  { agent: { id: 'a1', name: 'Sample: Agent', project_id: 'p1' }, model: 't1', keys: [] },
];
const versions = [
  overview.active,
  { ...versionOf(2), problem: 'The rule “Old” names “Sample: Gone”, which was removed.' },
  versionOf(1),
];

it('shows the policy in the order in which it decides, and the requests without a task', async () => {
  playEngine({
    'GET /policy': () => [200, overview],
    'GET /policy/versions': () => [200, versions],
    'GET /agents': () => [200, agents],
  });
  open(PolicyScreen);
  await screen.findByText('Active policy: version 3');
  const heads = screen.getAllByRole('heading').map((head) => head.textContent);
  const order = heads.filter((head) => /^\d\./.test(head ?? ''));
  expect(order).toEqual([
    '1. Hard limits come first',
    '2. Then the passed tests of the task',
    '3. Then the first rule that fits',
    '4. When a model fails',
    '5. Conversations and hard cases',
  ]);
  screen.getByText('A conversation stays with its model for 60 minutes.');
  screen.getByText('A model that fails is asked again once.');
  screen.getByText('For the data class “personal”: only on this computer.');
  screen.getByText('Some agents name a task that is not in the policy.');
  screen.getByText('12');
  // Reading alone changes nothing.
  expect(screen.queryByRole('button', { name: /^Remove/ })).toBeNull();
});

it('returns with one click, and says why another version cannot come back', async () => {
  const request = playEngine({
    'GET /policy': () => [200, overview],
    'GET /policy/versions': () => [200, versions],
    'GET /agents': () => [200, agents],
    'POST /policy/return': () => [200, overview],
  });
  open(PolicyScreen);
  await screen.findByText('The rule “Old” names “Sample: Gone”, which was removed.');
  fireEvent.click(await screen.findByRole('button', { name: 'Return to version 1' }));
  await waitFor(() =>
    expect(sent(request, 'POST', '/policy/return')).toEqual([{ version_id: 'v1', reason: '' }]),
  );
});

it('says that a policy changed by hand is not used', async () => {
  const damaged = { ...overview.active, words: null };
  damaged.version = { ...damaged.version, policy: null };
  playEngine({
    'GET /policy': () => [200, { ...overview, active: damaged }],
    'GET /policy/versions': () => [200, [damaged]],
  });
  open(PolicyScreen);
  await screen.findByText('This policy was changed outside of the app.');
  screen.getByRole('button', { name: 'Return to version 1' });
});

it('begins a draft from the active policy', async () => {
  const request = playEngine({
    'GET /policy': () => [200, overview],
    'GET /policy/versions': () => [200, versions],
    'GET /agents': () => [200, agents],
    'PUT /policy/draft': () => [200, { ...overview, draft }],
  });
  open(PolicyScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Change the policy' }));
  await screen.findByText('/router/policy/draft');
  expect(sent(request, 'PUT', '/policy/draft')).toEqual([{ policy, revision: null }]);
});

it('changes the order of the rules in the draft', async () => {
  const request = playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, review],
    'GET /agents': () => [200, agents],
    'PUT /policy/draft': () => [200, { ...overview, draft }],
  });
  open(DraftScreen);
  await screen.findByText('This is a draft. No request uses it yet.');
  await screen.findByText(/moves from “Sample: Frontier” to “Sample: Claims line v3”/);
  expect(screen.queryByRole('button', { name: 'Move “Claims” up' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Move “Claims” down' }));
  await waitFor(() => {
    const [body] = sent(request, 'PUT', '/policy/draft');
    expect(body.revision).toBe(4);
    expect(body.policy.rules.map((rule: { id: string }) => rule.id)).toEqual(['rule-2', 'rule-1']);
  });
});

it('adds a rule with its conditions and models', async () => {
  const request = playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, review],
    'GET /agents': () => [200, agents],
    'GET /choices': () => [
      200,
      [
        { model: 'line:l1', name: 'Sample: Claims line v3', kind: 'tuned', ready: true },
        { model: 't1', name: 'Sample: Open model', kind: 'open', ready: true },
      ],
    ],
    'PUT /policy/draft': () => [200, { ...overview, draft }],
  });
  open(DraftScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a rule' }));
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.click(await dialog.findByRole('button', { name: 'Save in the draft' }));
  dialog.getByText('Enter a name.');
  dialog.getByText('Choose at least one model above.');
  fireEvent.change(dialog.getByLabelText('Name'), { target: { value: 'Claims' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Save in the draft' }));
  await dialog.findByText('This name is taken.');
  fireEvent.change(dialog.getByLabelText('Name'), { target: { value: 'Personal claims' } });
  fireEvent.click(dialog.getByLabelText('Claims triage'));
  fireEvent.click(dialog.getByLabelText('personal'));
  fireEvent.click(dialog.getByLabelText('Sample: Open model'));
  fireEvent.click(dialog.getByLabelText('Sample: Claims line v3'));
  fireEvent.click(dialog.getByLabelText(/^The first one in this order/));
  fireEvent.click(dialog.getByRole('button', { name: 'Move “Sample: Claims line v3” up' }));
  fireEvent.change(dialog.getByLabelText('Kept for the end'), { target: { value: 't1' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Save in the draft' }));
  await waitFor(() => {
    const [body] = sent(request, 'PUT', '/policy/draft');
    expect(body.policy.rules.at(-1)).toMatchObject({
      name: 'Personal claims',
      when: { tasks: ['Claims triage'], data_classes: ['personal'], agents: [] },
      models: ['line:l1', 't1'],
      choose: 'in_order',
      last: 't1',
    });
  });
});

it('changes what happens when a model fails', async () => {
  const request = playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, review],
    'GET /agents': () => [200, agents],
    'PUT /policy/draft': () => [200, { ...overview, draft }],
  });
  open(DraftScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Change what happens' }));
  const dialog = within(await screen.findByRole('dialog'));
  const enter = (label: RegExp, value: string) =>
    fireEvent.change(dialog.getByLabelText(label), { target: { value } });
  const save = () => fireEvent.click(dialog.getByRole('button', { name: 'Save in the draft' }));
  await dialog.findByLabelText(/^How often/);
  enter(/^How often/, '6');
  enter(/^Time for the start/, '90');
  enter(/^Time for the whole/, '60');
  save();
  await dialog.findByText('Enter a whole number from 0 to 5.');
  dialog.getByText('Give the whole request at least as much time as the start.');
  enter(/^How often/, '2');
  enter(/^Time for the whole/, '600');
  save();
  await waitFor(() => {
    const [body] = sent(request, 'PUT', '/policy/draft');
    expect(body.policy.fallback).toEqual({ repeats: 2, start_seconds: 90, total_seconds: 600 });
  });
});

it('adds a rule for hard cases, and wants at least one sign', async () => {
  const request = playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, review],
    'GET /agents': () => [200, agents],
    'GET /choices': () => [200, [{ model: 't1', name: 'Sample: Frontier' }]],
    'PUT /policy/draft': () => [200, { ...overview, draft }],
  });
  open(DraftScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a rule for hard cases' }));
  const dialog = within(await screen.findByRole('dialog'));
  const save = () => fireEvent.click(dialog.getByRole('button', { name: 'Save in the draft' }));
  await dialog.findByLabelText('Name');
  save();
  await dialog.findByText('Enter a name.');
  dialog.getByText('Choose the stronger model.');
  dialog.getByText(/^Give at least one sign/);
  const enter = (label: string | RegExp, value: string) =>
    fireEvent.change(dialog.getByLabelText(label), { target: { value } });
  enter('Name', 'Unsure');
  enter('Stronger model', 't1');
  enter(/less sure/, '100');
  save();
  await dialog.findByText(/^Enter a number above 0 and below 100/);
  enter(/less sure/, '62.5');
  fireEvent.click(dialog.getByLabelText('It is empty'));
  fireEvent.click(dialog.getByLabelText(/unlike the training data/));
  save();
  await waitFor(() => {
    const [body] = sent(request, 'PUT', '/policy/draft');
    expect(body.policy.hard_cases).toEqual([
      {
        id: expect.any(String),
        name: 'Unsure',
        tasks: [],
        model: 't1',
        least_confidence: 0.625,
        checks: ['empty'],
        unfamiliar: true,
        warn_above_percent: 20,
      },
    ]);
  });
});

it('changes how long a conversation keeps its model', async () => {
  const request = playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, review],
    'GET /agents': () => [200, agents],
    'PUT /policy/draft': () => [200, { ...overview, draft }],
  });
  open(DraftScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Change the time' }));
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.change(await dialog.findByLabelText(/^A conversation keeps/), {
    target: { value: '0' },
  });
  fireEvent.click(dialog.getByRole('button', { name: 'Save in the draft' }));
  await waitFor(() =>
    expect(sent(request, 'PUT', '/policy/draft')[0].policy.conversation_minutes).toBe(0),
  );
});

it('needs a reason, and activates all of the draft', async () => {
  const request = playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, review],
    'GET /agents': () => [200, agents],
    'POST /policy/draft/activate': () => [200, overview],
  });
  open(DraftScreen);
  await screen.findByText('The check found nothing wrong.');
  fireEvent.click(screen.getByRole('button', { name: 'Activate all of it' }));
  await screen.findByText('Write why you change it.');
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Sample reason' } });
  fireEvent.click(screen.getByRole('button', { name: 'Activate all of it' }));
  await screen.findByText('/router/policy');
  expect(sent(request, 'POST', '/policy/draft/activate')).toEqual([
    { revision: 4, reason: 'Sample reason' },
  ]);
});

it('keeps the draft and leads to the decision when a person has to say yes first', async () => {
  playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, review],
    'GET /agents': () => [200, agents],
    'POST /policy/draft/activate': () => [
      409,
      { code: 'registry.gate_open', detail: 'Sample: Ask first.', next_step: 'Decide.' },
    ],
  });
  open(DraftScreen);
  await screen.findByText('The check found nothing wrong.');
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Sample reason' } });
  fireEvent.click(screen.getByRole('button', { name: 'Activate all of it' }));
  const link = await screen.findByRole('link', { name: 'Open “Decisions”' });
  expect(link.getAttribute('href')).toBe('/registry/gates');
  expect(screen.queryByText(/Decide\./)).toBeNull();
  expect(screen.getByLabelText<HTMLInputElement>('Reason').value).toBe('Sample reason');
});

it('shows both when the active policy changed, and lets the person keep the draft', async () => {
  const changed: Review = {
    ...review,
    can_activate: false,
    active_changed: { changes: [{ part: 'rule', text: 'The rule “Other” is gone.' }], moves: [] },
  };
  const request = playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, changed],
    'GET /agents': () => [200, agents],
    'PUT /policy/draft': () => [200, { ...overview, draft }],
  });
  open(DraftScreen);
  await screen.findByText('Version 3 became active after this draft was begun.');
  screen.getByText('The rule “Other” is gone.');
  screen.getByText('New rule “Claims”.');
  screen.getByText(/Another version became active. Look at both first/);
  fireEvent.click(screen.getByRole('button', { name: /^Keep my draft/ }));
  await waitFor(() =>
    expect(sent(request, 'PUT', '/policy/draft')[0]).toMatchObject({ based_on: 'v3', revision: 4 }),
  );
});

it('stops a draft with a problem, and names it', async () => {
  const text = 'The rule “Claims” names “Sample: Gone”, which was removed.';
  const wrong: Review = {
    ...review,
    can_activate: false,
    findings: [{ level: 'problem', code: 'router.policy_model_removed', text, part_id: 'rule-1' }],
  };
  playEngine({
    'GET /policy': () => [200, { ...overview, draft }],
    'GET /policy/draft/review': () => [200, wrong],
    'GET /agents': () => [200, agents],
  });
  open(DraftScreen);
  await screen.findByText(text);
  screen.getByText('1 problem stops this draft');
  screen.getByText('The check found a problem. Correct it first.');
});

it('shows the decision for a request that somebody enters', async () => {
  const request = playEngine({
    'GET /policy': () => [200, overview],
    'GET /policy/versions': () => [200, versions],
    'GET /agents': () => [200, agents],
    'POST /policy/try': () => [
      200,
      {
        target_id: null,
        reason: 'No model is allowed for this request.',
        task: null,
        unknown_task: true,
        policy_number: 3,
        rule_names: ['Claims', 'The rest'],
        limit_names: ['Personal data stays here'],
        candidates: [
          {
            target_id: 't1',
            name: 'Sample: Frontier',
            kind: 'frontier',
            verdict: 'refused',
            reason_code: 'router.region_not_allowed',
            reason: 'The limit does not allow “us”.',
            evaluation_id: null,
            estimated_cost: { amount_micros: '1200', currency: 'USD' },
          },
        ],
      },
    ],
  });
  open(PolicyScreen);
  fireEvent.change(await screen.findByLabelText(/^Task that the agent names/), {
    target: { value: 'Nobody knows it' },
  });
  fireEvent.change(screen.getByLabelText('Data class'), { target: { value: 'personal' } });
  fireEvent.click(screen.getByRole('button', { name: 'Show the decision' }));
  const result = within(await screen.findByRole('region', { name: 'The decision' }));
  result.getByText('No model is allowed for this request.');
  result.getByText('The policy does not know this task');
  result.getByText('Claims, The rest. The first one decided.');
  result.getByText('Not allowed');
  result.getByText('$0.0012');
  expect(sent(request, 'POST', '/policy/try')[0]).toMatchObject({
    agent_id: 'a1',
    task: 'Nobody knows it',
    data_class: 'personal',
    use_draft: false,
  });
});
