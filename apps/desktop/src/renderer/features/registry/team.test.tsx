import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { RightsProvider } from '../../app/rights';
import { TicketSettings } from './TicketSettings';
import { WhoDecides } from './WhoDecides';

/** Everybody here is made up. */
const PROJECT = '01900000-0000-7000-8000-000000000001';
const HERE = `/projects/${PROJECT}`;

const approvers: Schemas['ApproversView'] = {
  is_team: true,
  can_name: true,
  people: [
    { id: 'fay', name: 'Fay Sample', is_approver: true, is_shared: false },
    { id: 'ben', name: 'Ben Sample', is_approver: false, is_shared: false },
    { id: 'desk', name: 'Front desk', is_approver: false, is_shared: true },
  ],
  stand_ins: [],
};

const standIn: Schemas['StandInView'] = {
  id: 's1',
  name: 'Ben Sample',
  until: '2027-01-08T22:59:59Z',
  reason: 'Fay is away.',
  named_by: 'Fay Sample',
  named_at: '2026-12-25T10:00:00Z',
};

const tool: Schemas['TicketToolView'] = {
  kind: 'jira',
  url: 'https://bank.atlassian.example',
  account: 'app@example.com',
  place: 'PAY',
  ticket_type: 'Approval',
  approved_status: 'Approved',
  refused_status: 'Declined',
  group: '',
  gates: ['promotion', 'routing'],
  changed_by: 'Lena Sample',
  changed_at: '2026-12-25T10:00:00Z',
  worked_at: '2026-12-25T11:00:00Z',
  problem: null,
  next_step: null,
  failed_since: null,
  next_try_at: null,
  accounts: [],
};

const unknown: Schemas['TicketAccountView'] = {
  id: 'a1',
  name: 'Fay S.',
  person_id: null,
  person_name: null,
  matched_by: null,
};

type Bridge = NonNullable<Window['nx']>;

function playEngine(answers: Record<string, [number, unknown]>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [status, body] = answers[`${method} ${path.replace('/api/v1/registry', '')}`] ?? [
      404,
      {},
    ];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as Bridge;
  return request;
}

const sent = (request: ReturnType<typeof playEngine>, method: string) =>
  request.mock.calls
    .filter(([call]) => call.method === method)
    .map(([call]) => JSON.parse(String(call.body ?? 'null')));

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close() {
    this.open = false;
  };
});

afterEach(cleanup);

// Who stands in

it('names somebody who stands in, and ends it again', async () => {
  const request = playEngine({
    [`GET ${HERE}/approvers`]: [200, approvers],
    [`POST ${HERE}/stand-ins`]: [200, { ...approvers, stand_ins: [standIn] }],
    [`DELETE ${HERE}/stand-ins/s1`]: [200, approvers],
  });
  render(<WhoDecides projectId={PROJECT} />);
  await screen.findByText('Nobody stands in at the moment');
  click('Name somebody who stands in');
  const options = within(screen.getByLabelText('Person')).getAllByRole('option');
  // Fay may approve already, and nobody knows who sits at the front desk.
  expect(options.map((it) => it.textContent)).toEqual(['Choose somebody', 'Ben Sample']);
  click('Let them approve');
  expect(await screen.findByText('Choose the last day.')).toBeTruthy();
  type('Person', 'ben');
  type('Last day', '2027-01-08');
  type('Reason', 'Fay is away.');
  click('Let them approve');
  await screen.findByText(/Fay is away\. \(Fay Sample/);
  expect(sent(request, 'POST')).toEqual([
    {
      person_id: 'ben',
      until: new Date('2027-01-08T23:59:59').toISOString(),
      reason: 'Fay is away.',
    },
  ]);
  click('End: Ben Sample');
  click('End it');
  await screen.findByText('Nobody stands in at the moment');
});

it('offers nothing to somebody who may name nobody', async () => {
  playEngine({
    [`GET ${HERE}/approvers`]: [200, { ...approvers, can_name: false, stand_ins: [standIn] }],
  });
  render(<WhoDecides projectId={PROJECT} />);
  await screen.findByText('Ben Sample');
  expect(screen.queryByRole('button')).toBeNull();
});

it('shows neither card in the desktop app', async () => {
  const request = playEngine({
    [`GET ${HERE}/approvers`]: [200, { ...approvers, is_team: false, people: [] }],
    [`GET ${HERE}/ticket-tool`]: [200, { is_team: false, tool: null }],
  });
  render(
    <>
      <WhoDecides projectId={PROJECT} />
      <TicketSettings projectId={PROJECT} />
    </>,
  );
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  await vi.waitFor(() => expect(screen.queryByText(/Loading/)).toBeNull());
  expect(screen.queryByText('Who may approve')).toBeNull();
  expect(screen.queryByText('Decisions by ticket')).toBeNull();
});

// Tickets

function showTickets(answers: Record<string, [number, unknown]>) {
  const request = playEngine({ [`GET ${HERE}/approvers`]: [200, approvers], ...answers });
  render(
    <MemoryRouter>
      <TicketSettings projectId={PROJECT} />
    </MemoryRouter>,
  );
  return request;
}

it('connects Jira, and says what is missing first', async () => {
  const request = showTickets({
    [`GET ${HERE}/ticket-tool`]: [200, { is_team: true, tool: null }],
    [`PUT ${HERE}/ticket-tool`]: [200, { is_team: true, tool }],
  });
  await screen.findByText('People decide only in the app');
  click('Connect Jira or ServiceNow');
  click('Try it and save');
  expect(await screen.findByText('Enter an address that starts with https://')).toBeTruthy();
  type('Address', 'https://bank.atlassian.example');
  type(/Email of the account/, 'app@example.com');
  type('API token or access token', 'made-up-token');
  type('Key of the project', 'PAY');
  type('Issue type', 'Approval');
  type('Status that means approved', 'Approved');
  type('Status that means refused', 'Declined');
  fireEvent.click(screen.getByLabelText('Let the app connect to bank.atlassian.example'));
  click('Try it and save');
  await screen.findByText(/Works, last look/);
  expect(sent(request, 'PUT')).toEqual([
    {
      kind: 'jira',
      url: 'https://bank.atlassian.example',
      account: 'app@example.com',
      password: 'made-up-token',
      place: 'PAY',
      ticket_type: 'Approval',
      approved_status: 'Approved',
      refused_status: 'Declined',
      group: '',
      gates: ['promotion', 'routing'],
      allow_address: true,
      is_internal: false,
    },
  ]);
});

it('asks for other things when it is ServiceNow, and shows why it did not work', async () => {
  const request = showTickets({
    [`GET ${HERE}/ticket-tool`]: [200, { is_team: true, tool: null }],
    [`PUT ${HERE}/ticket-tool`]: [
      422,
      {
        code: 'registry.ticket_tool_not_set_up',
        title: 'This did not work',
        detail: 'ServiceNow did not accept the account or its password.',
        next_step: 'Enter both again in the settings for tickets.',
      },
    ],
  });
  await screen.findByText('People decide only in the app');
  click('Connect Jira or ServiceNow');
  fireEvent.click(screen.getByLabelText('ServiceNow'));
  expect((screen.getByLabelText('Table') as HTMLInputElement).value).toBe('change_request');
  expect(screen.queryByLabelText('Issue type')).toBeNull();
  type('Address', 'https://bank.service-now.example');
  type('User name', 'nx.app');
  type('Password', 'made-up');
  type(/Assignment group/, 'Model approvals');
  fireEvent.click(screen.getByLabelText(/Let the app connect to/));
  click('Try it and save');
  expect(await screen.findByText(/did not accept the account/)).toBeTruthy();
  expect(sent(request, 'PUT')[0]).toMatchObject({ group: 'Model approvals', ticket_type: '' });
});

it('says that the tool does not work, and that the app still decides', async () => {
  const broken = {
    ...tool,
    problem: 'Jira is busy or broken at the moment (error 503).',
    next_step: 'The app tries again by itself.',
    failed_since: '2026-12-25T11:30:00Z',
  };
  showTickets({ [`GET ${HERE}/ticket-tool`]: [200, { is_team: true, tool: broken }] });
  expect(await screen.findByText(/error 503/)).toBeTruthy();
  expect(screen.getByText(/Please decide in the app meanwhile/)).toBeTruthy();
  expect(screen.getByText('Does not work')).toBeTruthy();
});

it('lets an admin say who an account is', async () => {
  const known = { ...unknown, person_id: 'fay', person_name: 'Fay Sample', matched_by: 'Lena' };
  const request = showTickets({
    [`GET ${HERE}/ticket-tool`]: [200, { is_team: true, tool: { ...tool, accounts: [unknown] } }],
    [`PUT ${HERE}/ticket-accounts`]: [200, { is_team: true, tool: { ...tool, accounts: [known] } }],
  });
  await screen.findByText('Not known, so it does not count');
  click('Say who it is: Fay S.');
  type('Person in the app', 'fay');
  click('Save');
  await screen.findByText('Lena said so');
  expect(sent(request, 'PUT')).toEqual([{ account_id: 'a1', person_id: 'fay' }]);
});

it('leaves out what somebody without the right cannot do', async () => {
  playEngine({
    [`GET ${HERE}/approvers`]: [200, approvers],
    [`GET ${HERE}/ticket-tool`]: [200, { is_team: true, tool: { ...tool, accounts: [unknown] } }],
  });
  const mine = { everywhere: [], projects: [{ project_id: PROJECT, rights: ['look' as const] }] };
  render(
    <RightsProvider mine={mine}>
      <TicketSettings projectId={PROJECT} />
    </RightsProvider>,
  );
  await screen.findByText('Fay S.');
  expect(screen.queryByRole('button')).toBeNull();
});
