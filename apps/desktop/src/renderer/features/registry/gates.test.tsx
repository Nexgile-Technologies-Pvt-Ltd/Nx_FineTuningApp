import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { DecisionFacts, GateScreen } from './GateScreen';
import { GatesScreen } from './GatesScreen';
import { GateStateLabel } from './words';

const ID = '01900000-0000-7000-8017-000000000001';
const PROJECT = '01900000-0000-7000-8000-000000000001';

const gate: Schemas['GateView'] = {
  id: ID,
  kind: 'promotion',
  state: 'open',
  title: 'Release Sample line, v3',
  project_id: PROJECT,
  project_name: 'Sample project',
  problem_count: 0,
  opened_by: 'Local user',
  opened_at: '2026-12-01T09:00:00Z',
  changed_at: '2026-12-01T09:00:00Z',
  decision: null,
  line_id: null,
  subjects: [{ type: 'version', id: 'v', name: 'Sample line, v3', version: 'ab'.repeat(32) }],
  changes: [{ what: 'May answer real users', before: 'No', after: 'Yes' }],
  evidence: [
    { label: 'Tests', value: 'Every rule passed.', is_ok: true, ref: null, screen_path: null },
  ],
  problems: [],
  screen_path: '/registry/versions/v',
  seen: 'digest-1',
  override_ends_before: '2027-03-01T09:00:00Z',
  approvals: [],
  approvals_needed: 1,
  made_by: [{ name: 'Local user', did: ['trained it', 'changed its tests'] }],
  cannot_approve: null,
  is_team: false,
  ticket: null,
};

const decision: Schemas['DecisionView'] = {
  id: 'd1',
  gate_id: ID,
  title: gate.title,
  is_approved: true,
  is_valid: true,
  reason: 'Better on claims.',
  requested_by: 'Local user',
  decided_by: 'Local user',
  same_person: true,
  decided_at: '2026-12-01T10:00:00Z',
  is_automatic: false,
  by_rule: false,
  override_by: null,
  override_ends_at: null,
  ended_at: null,
  end_reason: null,
  approvals: [],
};

const failed: Schemas['GateView'] = {
  ...gate,
  problem_count: 1,
  problems: [{ id: 'evaluation.critical_cases', reason: '1 of 8 critical cases failed.' }],
};

type Bridge = NonNullable<Window['nx']>;

/** Plays the engine. A list of answers is given one after the other. */
function playEngine(answers: Record<string, [number, unknown][]>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1/registry', '').split('?');
    const left = answers[`${method} ${address}`] ?? [[404, {}]];
    const [status, body] = (left.length > 1 ? left.shift() : left[0]) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as Bridge;
  return request;
}

const sent = (request: ReturnType<typeof playEngine>, method: string) =>
  request.mock.calls
    .map(([call]) => call)
    .filter((call) => call.method === method)
    .map((call) => JSON.parse(call.body ?? '{}'));

const showGate = () =>
  render(
    <MemoryRouter>
      <GateScreen params={{ id: ID }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );

const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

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

it('approves only with a reason, and says that it is the same person', async () => {
  const done = { ...gate, state: 'approved', decision };
  const request = playEngine({
    [`GET /gates/${ID}`]: [[200, gate]],
    [`POST /gates/${ID}/decision`]: [[200, done]],
  });
  showGate();
  await screen.findByRole('heading', { name: gate.title });
  expect(screen.getByText(/you decide about your own work/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Save the decision' }));
  await screen.findByText('Write a reason.');
  expect(screen.getByText('Trained it and changed its tests.')).toBeTruthy();
  expect(sent(request, 'POST')).toEqual([]);
  fireEvent.click(screen.getByLabelText('Approve'));
  fill('Reason', ' Better on claims. ');
  fireEvent.click(screen.getByRole('button', { name: 'Save the decision' }));
  await screen.findByText(/No second person looked at it/);
  expect(sent(request, 'POST')).toEqual([
    { seen: 'digest-1', approve: true, reason: 'Better on claims.' },
  ]);
  expect(screen.getByRole('link', { name: 'Go on with this step' })).toBeTruthy();
});

it('offers no normal approval when there are problems, only a named person and a last day', async () => {
  const request = playEngine({
    [`GET /gates/${ID}`]: [[200, failed]],
    [`POST /gates/${ID}/decision`]: [
      [200, { ...failed, state: 'approved', decision: { ...decision, override_by: 'Dana' } }],
    ],
  });
  showGate();
  await screen.findByText('It cannot be approved in the normal way');
  expect(screen.getByText('1 of 8 critical cases failed.')).toBeTruthy();
  expect(screen.queryByLabelText('Approve')).toBeNull();
  fireEvent.click(screen.getByLabelText(/Allow it for a limited time/));
  fill('Reason', 'The old one is broken.');
  fireEvent.click(screen.getByRole('button', { name: 'Allow it until this day' }));
  await screen.findByText('Write the name.');
  expect(screen.getByText('Choose the last day.')).toBeTruthy();
  fill('Who answers for it', 'Dana Sample');
  fill('Last day', '2027-01-15');
  fireEvent.click(screen.getByRole('button', { name: 'Allow it until this day' }));
  await screen.findByText(/Dana answers for it, until/);
  const [body] = sent(request, 'POST');
  expect(body.override.approver_name).toBe('Dana Sample');
  expect(new Date(body.override.ends_at).getTime()).toBe(new Date('2027-01-15T23:59:59').getTime());
});

it('shows the new evidence when it changed, and decides nothing', async () => {
  const changed = {
    code: 'registry.gate_changed',
    detail: 'Something on this page changed.',
    next_step: 'Look at the changed page, then decide again.',
  };
  playEngine({
    [`GET /gates/${ID}`]: [
      [200, gate],
      [200, { ...failed, seen: 'digest-2' }],
    ],
    [`POST /gates/${ID}/decision`]: [[409, changed]],
  });
  showGate();
  fireEvent.click(await screen.findByLabelText('Approve'));
  fill('Reason', 'Better.');
  fireEvent.click(screen.getByRole('button', { name: 'Save the decision' }));
  await screen.findByText('Something on this page changed, so nothing was decided');
  expect(screen.getByText('1 of 8 critical cases failed.')).toBeTruthy();
});

it('turns a gate off only with a reason', async () => {
  const setting = (kind: string, more: object = {}) => ({
    kind,
    is_on: true,
    can_be_off: true,
    approvals_needed: 1,
    can_ask_two: false,
    reason: null,
    changed_by: null,
    changed_at: null,
    ...more,
  });
  const off = { is_on: false, reason: 'Only my files.', changed_by: 'Local user' };
  const request = playEngine({
    'GET /gates': [[200, { items: [gate], next_cursor: null }]],
    [`GET /projects/${PROJECT}/gates`]: [[200, [setting('source'), setting('refresh')]]],
    [`PUT /projects/${PROJECT}/gates/source`]: [
      [200, setting('source', { ...off, changed_at: '2026-12-01T09:00:00Z' })],
    ],
  });
  render(
    <MemoryRouter>
      <GatesScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
  await screen.findByText(gate.title);
  const lists = request.mock.calls
    .map(([call]) => call.path)
    .filter((it) => it.includes('/gates?'));
  expect(lists[0]).toContain(`project_id=${PROJECT}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Turn off: New source' }));
  fill('Reason', 'Only my files.');
  fireEvent.click(screen.getByRole('button', { name: 'Turn off' }));
  await screen.findByText(/Only my files\. \(Local user/);
  expect(sent(request, 'PUT')).toEqual([{ is_on: false, reason: 'Only my files.' }]);
});

// On the team server

it('lets nobody approve their own work, and says why', async () => {
  const why = 'Ana Sample trained it, so another person has to approve it.';
  const own = { ...gate, is_team: true, cannot_approve: why };
  const refused = { ...own, state: 'refused', decision: { ...decision, is_approved: false } };
  const request = playEngine({
    [`GET /gates/${ID}`]: [[200, own]],
    [`POST /gates/${ID}/decision`]: [[200, refused]],
  });
  showGate();
  await screen.findByText(why);
  expect(screen.queryByLabelText('Approve')).toBeNull();
  expect(screen.queryByText(/you decide about your own work/)).toBeNull();
  fireEvent.click(screen.getByLabelText('Refuse'));
  fill('Reason', 'I found a mistake.');
  fireEvent.click(screen.getByRole('button', { name: 'Refuse' }));
  await screen.findByText('The decision');
  expect(sent(request, 'POST')[0].approve).toBe(false);
});

it('shows who approved until now, and what does not count any more', async () => {
  const approval = { at: '2026-12-01T09:30:00Z', reason: 'Good on claims.', is_outdated: false };
  const waiting = {
    ...gate,
    is_team: true,
    approvals_needed: 2,
    approvals: [
      { ...approval, name: 'Omar Sample', is_outdated: true },
      { ...approval, name: 'Lena Sample' },
    ],
  };
  playEngine({
    [`GET /gates/${ID}`]: [[200, waiting]],
    [`POST /gates/${ID}/decision`]: [
      [
        200,
        {
          ...waiting,
          state: 'approved',
          decision: {
            ...decision,
            decided_by: 'Fay Sample',
            same_person: false,
            approvals: [
              { ...approval, name: 'Lena Sample' },
              { ...approval, name: 'Fay Sample' },
            ],
          },
        },
      ],
    ],
  });
  showGate();
  await screen.findByText('1 of 2');
  expect(screen.getByText(/Something changed since then, so it does not count/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText('Approve'));
  fill('Reason', 'Yes.');
  fireEvent.click(screen.getByRole('button', { name: 'Save the decision' }));
  await screen.findByText('Also approved by Lena Sample');
});

it('asks for two people with a reason, and keeps the gate for a release on', async () => {
  const setting = {
    kind: 'promotion',
    is_on: true,
    can_be_off: false,
    approvals_needed: 1,
    can_ask_two: true,
    reason: null,
    changed_by: null,
    changed_at: null,
  };
  const request = playEngine({
    'GET /gates': [[200, { items: [], next_cursor: null }]],
    [`GET /projects/${PROJECT}/gates`]: [[200, [setting]]],
    [`PUT /projects/${PROJECT}/gates/promotion`]: [[200, { ...setting, approvals_needed: 2 }]],
  });
  render(
    <MemoryRouter>
      <GatesScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
  await screen.findByText('One other person');
  expect(screen.queryByRole('button', { name: /Turn off/ })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /Ask two people/ }));
  fill('Reason', 'A rule of the bank.');
  fireEvent.click(screen.getByRole('button', { name: 'Ask two people' }));
  await screen.findByText('Two other people');
  expect(sent(request, 'PUT')).toEqual([
    { is_on: true, approvals_needed: 2, reason: 'A rule of the bank.' },
  ]);
});

it('shows the ticket, and what to do when the tool is down', async () => {
  const ticket: Schemas['TicketView'] = {
    tool: 'Jira',
    key: 'PAY-12',
    url: 'https://bank.atlassian.example/browse/PAY-12',
    step: 'open',
    status: 'Approved',
    note: 'The answer of Ana Sample does not count. Ana Sample trained it.',
    added_at: '2026-12-01T09:05:00Z',
    read_at: '2026-12-01T09:10:00Z',
    problem: 'Jira is busy or broken at the moment (error 503).',
  };
  const answered = { ...gate, is_team: true, state: 'approved', decision, ticket };
  const request = playEngine({
    [`GET /gates/${ID}`]: [
      [200, { ...gate, is_team: true, ticket }],
      [200, { ...answered, ticket: { ...ticket, step: 'done', problem: null } }],
    ],
    [`POST /gates/${ID}/ticket`]: [[200, { ...gate, is_team: true, ticket }]],
  });
  showGate();
  const link = await screen.findByRole('link', { name: 'PAY-12' });
  expect(link.getAttribute('href')).toBe(ticket.url);
  expect(screen.getByText(/The ticket is brought up to date later/)).toBeTruthy();
  expect(screen.getByText(/does not count/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Look now' }));
  await screen.findByText('The decision', undefined, { timeout: 4000 });
  expect(request.mock.calls.filter(([call]) => call.method === 'POST')).toHaveLength(1);
  expect(screen.queryByRole('button', { name: 'Look now' })).toBeNull();
});

it('says that nobody looked at a release by a rule', () => {
  const decided = { is_automatic: true, by_rule: true, decided_by: 'Dana', approvals: [] };
  render(
    <MemoryRouter>
      <GateStateLabel
        gate={{ ...gate, state: 'approved', decision: { ...decision, ...decided } }}
      />
      <DecisionFacts decision={{ ...decision, ...decided }} />
    </MemoryRouter>,
  );
  expect(screen.getByText('Not asked, by a rule')).toBeTruthy();
  expect(screen.getByText(/without a question\. Dana had allowed this/)).toBeTruthy();
});
