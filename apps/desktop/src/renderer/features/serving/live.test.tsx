import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { LiveLineScreen } from './LiveLineScreen';
import { LiveLinesScreen } from './LiveLinesScreen';
import type { Copies, LiveLineDetail, VersionSwitch } from './words';

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const LINE = '01900000-0000-7000-8000-000000000003';
const API = `/api/v1/serving/lines/${LINE}`;

const change: VersionSwitch = {
  id: '01900000-0000-7000-8000-000000000021',
  from_version_id: 'version-1',
  from_name: 'v1',
  to_version_id: 'version-2',
  to_name: 'v2',
  is_rollback: false,
  state: 'done',
  had_break: false,
  started_at: '2026-12-25T09:00:00Z',
  ended_at: '2026-12-25T09:01:00Z',
};

const line: LiveLineDetail = {
  line_id: LINE,
  line_name: 'Expenses',
  project_id: '01900000-0000-7000-8000-000000000004',
  project_name: 'Finance',
  live: {
    version_id: 'version-2',
    name: 'v2',
    state: 'ready',
    since: '2026-12-25T09:01:00Z',
    precision: '4 bit',
  },
  way_back: { version_id: 'version-1', name: 'v1', ready_until: '2026-12-25T09:31:00Z' },
  last_switch: change,
  choices: [
    {
      version_id: 'version-3',
      name: 'v3',
      status: 'candidate',
      is_live: false,
      blocked_reason: 'v3 has no release.',
      next_step: 'Run the evaluation.',
    },
    { version_id: 'version-2', name: 'v2', status: 'live', is_live: true },
    { version_id: 'version-1', name: 'v1', status: 'rollback_target', is_live: false },
  ],
  switches: [change],
};

const NONE = {
  line_id: LINE,
  since: '2026-12-24T10:00:00Z',
  until: '2026-12-25T10:00:00Z',
  kept_days: 90,
  versions: [],
  copies: [],
};

const GUARDRAILS = {
  line_id: LINE,
  line_name: 'Expenses',
  is_live: true,
  settings: { mode: 'off', when_check_fails: 'closed', message: 'Stopped.', rules: [] },
  revision: 0,
  small_models: [],
};

const COPIES: Copies = {
  line_id: LINE,
  line_name: 'Expenses',
  limits: { least: 1, most: 1, limit_ms: null },
  is_live: true,
  servers: [{ gpu: 'Sample GPU 24 GB', is_ready: true }],
  places: 8,
  running: 3,
  waiting: 0,
  p95_ms: null,
  answers: 0,
  gpus: 3,
};

type Call = { method: string; path: string; body?: unknown };
let calls: Call[];
let shown: LiveLineDetail;
let copies: Copies;
let answer: { status: number; body: unknown };

beforeEach(() => {
  calls = [];
  shown = line;
  copies = COPIES;
  answer = { status: 202, body: change };
  window.nx = {
    request: async ({ method, path, body }: { method: string; path: string; body?: string }) => {
      calls.push({ method, path, body: body ? JSON.parse(body) : undefined });
      const isFigures = path.includes('/figures');
      const is =
        path === '/api/v1/serving/lines'
          ? { items: [shown] }
          : path.includes('/guardrails')
            ? GUARDRAILS
            : path.includes('/scaling')
              ? copies
              : isFigures
                ? NONE
                : shown;
      const reply = method === 'GET' ? { status: 200, body: is } : answer;
      return {
        status: reply.status,
        contentType: reply.status >= 400 ? 'application/problem+json' : 'application/json',
        body: reply.body === null ? '' : JSON.stringify(reply.body),
      };
    },
  } as unknown as Bridge;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const open = () =>
  render(
    <MemoryRouter>
      <LiveLineScreen params={{ lineId: LINE }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
const posts = () => calls.filter((call) => call.method === 'POST');
const button = (name: string) => screen.findByRole('button', { name });

it('lists the lines with the version that is live', async () => {
  render(
    <MemoryRouter>
      <LiveLinesScreen params={{}} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
  expect(await screen.findByRole('link', { name: 'Expenses' })).toBeTruthy();
  expect(screen.getByText('Ready')).toBeTruthy();
  expect(screen.getByText('Finance')).toBeTruthy();
  expect(screen.getByText('v1, still loaded')).toBeTruthy();
  expect(screen.getByText('Switch from v1 to v2: Done')).toBeTruthy();
});

it('rolls back with one button', async () => {
  open();
  fireEvent.click(await button('Roll back to v1'));
  await waitFor(() =>
    expect(posts()).toEqual([{ method: 'POST', path: `${API}/rollback`, body: {} }]),
  );
  expect(screen.queryByRole('alertdialog')).toBeNull();
});

it('offers only released versions, and says what the others need', async () => {
  open();
  const options = await screen.findAllByRole('option');
  expect(options.map((it) => it.textContent)).not.toContain('v2'); // It is live already.
  const blocked = options.find((it) => it.textContent?.includes('v3')) as HTMLOptionElement;
  expect(blocked.disabled).toBe(true);
  expect(screen.getByText(/v3 has no release. Run the evaluation./)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Version'), { target: { value: 'version-1' } });
  fireEvent.change(screen.getByLabelText(/^Reason/), { target: { value: 'Better' } });
  fireEvent.click(await button('Switch'));
  await waitFor(() =>
    expect(posts()[0]).toEqual({
      method: 'POST',
      path: `${API}/switch`,
      body: { version_id: 'version-1', allow_break: false, reason: 'Better' },
    }),
  );
});

it('says what goes on during a switch, and starts no second one', async () => {
  shown = { ...line, last_switch: { ...change, state: 'checking', to_name: 'v3' } };
  open();
  expect(await screen.findByText('Switch from v1 to v3: Checking the new version')).toBeTruthy();
  fireEvent.click(await button('Roll back to v1'));
  expect(posts()).toEqual([]);
  expect(screen.getAllByText('Wait until the switch has ended.').length).toBeGreaterThan(0);
});

it('asks before a break', async () => {
  shown = {
    ...line,
    last_switch: {
      ...change,
      state: 'needs_consent',
      reason: 'There is not enough memory for both versions.',
    },
  };
  open();
  expect(await screen.findByText(/There is not enough memory for both versions/)).toBeTruthy();
  expect(posts()).toEqual([]);
  fireEvent.click(await button('Switch with a short break'));
  await waitFor(() =>
    expect(posts()[0]?.body).toEqual({ version_id: 'version-2', allow_break: true }),
  );
});

it('shows why a rollback is not possible, with the next version', async () => {
  answer = {
    status: 409,
    body: {
      code: 'serving.no_rollback',
      detail: 'v1 cannot take over any more. The next possible version is v0.',
      next_step: 'Switch to v0, if that is the one you want.',
    },
  };
  open();
  fireEvent.click(await button('Roll back to v1'));
  expect(await screen.findByText(/The next possible version is v0/)).toBeTruthy();
});

it('takes a line down only after a question', async () => {
  answer = { status: 204, body: null };
  open();
  fireEvent.click(await button('Take the line down'));
  const dialog = await screen.findByRole('alertdialog');
  expect(posts()).toEqual([]);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Take it down' }));
  await waitFor(() => expect(posts()[0]?.path).toBe(`${API}/take-down`));
});

it('can start a live version again that does not run', async () => {
  shown = {
    ...line,
    last_switch: null,
    live: {
      version_id: 'version-2',
      name: 'v2',
      state: 'failed',
      reason: 'The add-on pack is not installed.',
      next_step: 'Install it.',
    },
  };
  open();
  expect(await screen.findByText('The add-on pack is not installed.')).toBeTruthy();
  fireEvent.click(await button('Start it again'));
  await waitFor(() =>
    expect(posts()[0]?.body).toEqual({ version_id: 'version-2', allow_break: false }),
  );
});

it('shows how many servers answer, and how fast', async () => {
  copies = {
    ...COPIES,
    limits: { least: 1, most: 3, limit_ms: 1500 },
    servers: [
      { gpu: 'Sample GPU 24 GB', is_ready: true },
      { gpu: 'Sample GPU 24 GB', is_ready: false },
    ],
    waiting: 2,
    p95_ms: 1720,
    answers: 41,
  };
  open();
  expect(
    await screen.findByText(
      'The app keeps between 1 and 3 servers, each on a GPU of its own, so that the first word comes within 1.5 s.',
    ),
  ).toBeTruthy();
  expect(
    screen.getByText('Sample GPU 24 GB (answers), Sample GPU 24 GB (is loading)'),
  ).toBeTruthy();
  expect(screen.getByText('3 of 8 places in use, 2 waiting')).toBeTruthy();
  expect(
    screen.getByText('95 of 100 questions within 1.7 s, over the limit of 1.5 s (41 questions)'),
  ).toBeTruthy();
});

it('says why there is no further server', async () => {
  copies = {
    ...COPIES,
    limits: { least: 1, most: 2, limit_ms: null },
    blocked: { by: 'no_gpu', reason: 'No GPU is free.', next_step: 'Stop another model.' },
  };
  open();
  expect(await screen.findByText('This model needs one more server. No GPU is free.')).toBeTruthy();
  expect(
    screen.getByText(/Stop another model\. Until then, questions wait for a free place\./),
  ).toBeTruthy();
});

it('changes the number of servers, and checks what was typed', async () => {
  answer = { status: 200, body: COPIES };
  open();
  fireEvent.click(await button('Change the number of servers'));
  const type = (label: RegExp, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  type(/Fewest servers/, '3');
  type(/Most servers/, '2');
  type(/Longest time to the first word/, '0');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText('This is less than the smallest number of servers.')).toBeTruthy();
  expect(screen.getByText(/from 0\.1 to 600/)).toBeTruthy();
  type(/Fewest servers/, '0');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByText('Enter a whole number from 1 to 16.')).toBeTruthy();
  expect(calls.some((call) => call.method === 'PUT')).toBe(false);

  type(/Fewest servers/, '1');
  type(/Longest time to the first word/, '1.5');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() =>
    expect(calls.filter((call) => call.method === 'PUT')).toEqual([
      { method: 'PUT', path: `${API}/scaling`, body: { least: 1, most: 2, limit_ms: 1500 } },
    ]),
  );
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
});

it('says when something is not as in the tests', async () => {
  const live = line.live as NonNullable<LiveLineDetail['live']>;
  const said = 'It was tested on Sample GPU A and runs on Sample GPU B.';
  shown = { ...line, live: { ...live, unlike_tests: said } };
  open();
  expect(await screen.findByText('Something is not as in its tests.')).toBeTruthy();
  expect(screen.getByText(new RegExp(said))).toBeTruthy();
  const link = screen.getByRole('link', { name: 'Look at smaller builds' });
  expect(link.getAttribute('href')).toBe('/serving/builds/version-2');
});
