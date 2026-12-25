import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { RightsProvider } from '../../app/rights';
import { AlertsNotice, AlertsScreen } from './AlertsScreen';
import { type Alert, type Alerts, causesOf, keyToLimit, logPath, numbersOf } from './alerts';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

type Answer = [status: number, body: unknown];

function playEngine(answers: Record<string, (call: { body: string }) => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const url = new URL(path, 'http://engine');
    const [status, value] = answers[`${method} ${url.pathname.replace('/api/v1/router', '')}`]?.({
      body: String(body),
    }) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const key = {
  id: 'key-2',
  ending: 'ab12',
  agent_id: 'agent-1',
  agent_name: 'Sample: Claims agent',
  is_working: true,
  expensive_per_hour: null,
};
const alert = (more: Partial<Alert> = {}): Alert => ({
  id: 'alert-1',
  kind: 'share',
  scope: 'key',
  key,
  task: null,
  state: 'open',
  began_at: '2026-12-25T10:30:00Z',
  found_at: '2026-12-25T10:41:00Z',
  last_at: '2026-12-25T11:00:00Z',
  ended_at: null,
  percent: 90,
  highest_percent: 92,
  usual_percent: 5.2,
  is_new: false,
  requests: 100,
  expensive: 90,
  usual_per_hour: 4,
  allowed_percent: null,
  decided_at: null,
  decided_by: null,
  causes: {
    looked_at: 90,
    keys: [{ key, requests: 90 }],
    tasks: [{ name: 'triage', requests: 90 }],
    users: [{ name: 'f'.repeat(32), requests: 80 }],
    hard_cases: 88,
    fallbacks: 0,
    policy_number: null,
    move: null,
  },
  ...more,
});
const problem = (detail: string) => ({
  type: 'about:blank',
  title: 'No',
  status: 400,
  detail,
  code: 'router.sample',
  next_step: null,
  trace_id: 'trace-1',
});
const alerts = (more: Partial<Alerts> = {}): Alerts => ({
  open: [],
  decided: [],
  exceptions: [],
  requests_seen: 5000,
  requests_needed: 200,
  days: 14,
  ...more,
});

const open = () =>
  render(
    <MemoryRouter>
      <AlertsScreen params={{}} query={new URLSearchParams()} />
    </MemoryRouter>,
  );

it('says what happened, and one click makes it an exception', async () => {
  let found = alerts({ open: [alert()] });
  const request = playEngine({
    'GET /share-alerts': () => [200, found],
    'POST /share-alerts/alert-1/expected': () => {
      const done = alert({ state: 'expected', allowed_percent: 97, decided_by: 'Local user' });
      found = alerts({ exceptions: [done], decided: [done] });
      return [204, null];
    },
  });
  open();
  const one = within(
    await screen.findByRole('article', { name: /Sample: Claims agent, key …ab12/ }),
  );
  expect(
    one.getByText(/90% of 100 requests went to an expensive model\. Usual is 5%\./),
  ).toBeTruthy();
  expect(one.getByText(/It goes on\./)).toBeTruthy();
  expect(one.getByText(/One user behind the agent made 80 of the last 90/)).toBeTruthy();
  expect(one.getByText(/A rule for hard cases sent up 88/)).toBeTruthy();
  const link = one.getByRole('link', { name: 'See the requests in the log' });
  expect(link.getAttribute('href')).toBe(`/router/log?agent=agent-1&user=${'f'.repeat(32)}`);

  fireEvent.click(one.getByRole('button', { name: 'This is expected' }));
  expect(await screen.findByText('Nothing unusual')).toBeTruthy();
  const exception = within(await screen.findByRole('grid', { name: 'What is expected' }));
  expect(exception.getByText('97%')).toBeTruthy();
  expect(request.mock.calls.filter(([call]) => call.method === 'POST')).toHaveLength(1);
});

it('keeps the alert and says why when the decision was not saved', async () => {
  playEngine({
    'GET /share-alerts': () => [200, alerts({ open: [alert()] })],
    'POST /share-alerts/alert-1/misuse': () => [400, problem('Somebody was faster.')],
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'It was misuse' }));
  expect(await screen.findByText(/Somebody was faster/)).toBeTruthy();
  expect(screen.getByRole('article')).toBeTruthy();
});

it('gives the key a limit, and leaves its other limits as they are', async () => {
  const saved: unknown[] = [];
  const whole = {
    id: 'key-2',
    agent_id: 'agent-1',
    ending: 'ab12',
    is_test: false,
    tasks: null,
    requests_per_minute: 60,
    tokens_per_minute: null,
    expensive_per_hour: null,
    replaces: null,
    created_at: '2026-12-01T10:00:00Z',
    expires_at: null,
    revoked_at: null,
    last_used_at: null,
  };
  playEngine({
    'GET /share-alerts': () => [200, alerts({ open: [alert()] })],
    'GET /agents': () => [200, [{ agent: { id: 'agent-1', name: 'Sample' }, keys: [whole] }]],
    'GET /policy': () => [200, { active: { version: { policy: { tasks: [] } } } }],
    'PUT /keys/key-2': ({ body }) => {
      saved.push(JSON.parse(body));
      return [200, whole];
    },
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Limit the key…' }));
  expect(await screen.findByText(/never sent more than 4 requests an hour/)).toBeTruthy();
  fireEvent.change(await screen.findByLabelText(/Most requests to expensive models in an hour/), {
    target: { value: '10' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(saved[0]).toEqual({
    tasks: null,
    expires_at: null,
    requests_per_minute: 60,
    tokens_per_minute: null,
    expensive_per_hour: 10,
  });
});

it('ends an exception after a question', async () => {
  let found = alerts({
    exceptions: [alert({ state: 'expected', allowed_percent: 97, decided_by: 'Local user' })],
  });
  playEngine({
    'GET /share-alerts': () => [200, found],
    'POST /share-alerts/alert-1/watch-again': () => {
      found = alerts({ decided: [alert({ state: 'watched' })] });
      return [204, null];
    },
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: /^Watch again: Sample: Claims/ }));
  const question = within(await screen.findByRole('alertdialog'));
  fireEvent.click(question.getByRole('button', { name: 'Watch again' }));
  expect(await screen.findByText('Was expected, watched again')).toBeTruthy();
  expect(screen.queryByRole('grid', { name: 'What is expected' })).toBeNull();
});

it('says that it still learns', async () => {
  playEngine({ 'GET /share-alerts': () => [200, alerts({ requests_seen: 12 })] });
  open();
  expect(await screen.findByText(/It has seen 12 of the 200 requests/)).toBeTruthy();
  expect(screen.getByText('Nothing unusual')).toBeTruthy();
});

it('shows an error with a way out', async () => {
  let works = false;
  playEngine({
    'GET /share-alerts': () => (works ? [200, alerts()] : [500, problem('The log is not there.')]),
  });
  open();
  expect(await screen.findByText(/The log is not there/)).toBeTruthy();
  works = true;
  fireEvent.click(screen.getByRole('button', { name: /again/i }));
  expect(await screen.findByText('Nothing unusual')).toBeTruthy();
});

it('tells on the first screen that an alert waits, and nothing to somebody who may not see it', async () => {
  const request = playEngine({
    'GET /share-alerts': () => [200, alerts({ open: [alert(), alert({ id: 'alert-2' })] })],
  });
  const { unmount } = render(
    <MemoryRouter>
      <AlertsNotice />
    </MemoryRouter>,
  );
  expect(await screen.findByText(/2 alerts wait for you/)).toBeTruthy();
  unmount();
  request.mockClear();
  render(
    <MemoryRouter>
      <RightsProvider mine={{ everywhere: [], projects: [] }}>
        <AlertsNotice />
      </RightsProvider>
    </MemoryRouter>,
  );
  expect(request).not.toHaveBeenCalled();
});

it('explains a repeated passage and who sends it', () => {
  const passage = alert({
    kind: 'passage',
    scope: 'task',
    key: null,
    task: 'triage',
    requests: 12,
    expensive: 11,
  });
  expect(numbersOf(passage)).toBe(
    'It stood in at least 12 questions, and 11 of them had the sign of a hard case.',
  );
  expect(causesOf(passage)).toContain(
    'Most of the last 90 requests with it came from: Sample: Claims agent, key …ab12 (90).',
  );
  expect(keyToLimit(passage)?.id).toBe('key-2');
  expect(logPath(passage)).toContain('task=triage');
  const spread = { ...passage.causes, keys: [{ key, requests: 20 }] };
  expect(keyToLimit({ ...passage, causes: spread })).toBeNull();
});

it('names the policy, the move and failed models as causes', () => {
  const causes = {
    ...alert().causes,
    fallbacks: 60,
    policy_number: 12,
    move: { task: 'triage', to_name: 'Sample: Strong', percent: 50 },
  };
  const words = causesOf(alert({ causes })).join(' ');
  expect(words).toContain('The move of “triage” to “Sample: Strong” went to 50%');
  expect(words).toContain('Version 12 of the policy');
  expect(words).toContain('In 60 of the last 90 expensive requests, another model had failed');
});
