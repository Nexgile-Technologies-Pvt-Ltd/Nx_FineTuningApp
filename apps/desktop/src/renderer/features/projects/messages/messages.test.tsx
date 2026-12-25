/** The page of the messages inside the real frame, with a made-up engine. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../../shared/bridge';
import { App } from '../../../app/App';
import type { MyRights } from '../../../app/rights';
import {
  ABOUTS,
  aboutWords,
  type Channel,
  channelState,
  placeOf,
  type Rule,
  type Sent,
  when,
} from './words';

const channel = (more: Partial<Channel> = {}): Channel => ({
  id: 'c1',
  kind: 'slack',
  name: 'Slack of the claims team',
  is_on: true,
  host: 'hooks.slack.com',
  port: 443,
  security: null,
  sender: null,
  user: null,
  failing_since: null,
  is_stopped: false,
  next_try_at: null,
  error: null,
  next_step: null,
  last_sent_at: '2026-12-25T09:00:00Z',
  ...more,
});

const mail = channel({
  id: 'c2',
  kind: 'email',
  name: 'Mail server',
  host: 'smtp.example.com',
  port: 587,
  security: 'starttls',
  sender: 'app@example.com',
  user: 'app',
});

const rule = (more: Partial<Rule> = {}): Rule => ({
  id: 'r1',
  channel_id: 'c1',
  project_id: null,
  person_id: null,
  person_name: '',
  address: '',
  about: ['approval', 'budget'],
  time_zone: 'Europe/Berlin',
  quiet_from: null,
  quiet_until: null,
  summary_at: null,
  is_on: true,
  ...more,
});

const message = (more: Partial<Sent> = {}): Sent => ({
  id: 'm1',
  channel_id: 'c1',
  channel_name: 'Slack of the claims team',
  person_name: '',
  address: '',
  summary: 'Nx FineTuningApp: 1 failure',
  item_count: 1,
  state: 'unclear',
  error: 'hooks.slack.com took the message and did not say whether it arrived.',
  next_step: 'Look there. If it is not there, send it again here.',
  created_at: '2026-12-25T09:00:00Z',
  ended_at: '2026-12-25T09:00:10Z',
  ...more,
});

const PROJECT = {
  id: 'p1',
  name: 'Sample: Claims',
  business_unit: 'Sample: Insurance',
  owner_name: 'Dana (made up)',
  cost_centre: null,
  budget: null,
  data_folder: null,
  is_sample: false,
  created_at: '2026-12-25T09:00:00Z',
  updated_at: '2026-12-25T09:00:00Z',
  archived_at: null,
};

let channels: Channel[];
let rules: Rule[];
let messages: Sent[];
let people: { has_list: boolean; people: { id: string; name: string; email: string | null }[] };
let rights: MyRights | undefined;
/** What the engine says to a new or changed channel, in turn. Then it takes it. */
let refusals: string[];
const sent: { method: string; path: string; body: Record<string, unknown> | null }[] = [];

const page = (items: unknown[]) => ({ items, next_cursor: null });

function answer({ method, path, body }: EngineRequest): unknown {
  const { pathname, searchParams } = new URL(path, 'http://engine');
  if (method !== 'GET') sent.push({ method, path: pathname, body: JSON.parse(body || 'null') });
  const parts = pathname.split('/').slice(3);
  if (parts[0] === 'core') {
    return {
      modules: [{ name: 'projects', title: 'Projects', source: 'real' }],
      sample_data_from: [],
      version: '0.1.0',
    };
  }
  if (parts[0] === 'security') return rights;
  if (parts[0] !== 'projects') return undefined;
  if (parts[1] !== 'messages') {
    if (parts[2] === 'guide') return { guide: null };
    return parts[1] ? PROJECT : page([PROJECT]);
  }
  if (parts[2] === 'people') return people;
  if (parts[2] === 'rules') return method === 'GET' ? page(rules) : rule();
  if (parts[2] === 'sent') {
    if (method !== 'GET') return {};
    const isLost = searchParams.get('not_delivered') === 'true';
    return page(messages.filter((one) => !isLost || one.state === 'unclear'));
  }
  if (method === 'GET') return channels;
  if (parts[4] === 'test') return {};
  const code = refusals.shift();
  if (code) return { code, detail: `Refused: ${code}.`, next_step: 'Check the address.' };
  const made = channel(JSON.parse(body ?? '{}') as Partial<Channel>);
  if (method !== 'POST') return made;
  channels = [...channels, made];
  return { channel: made, signing_key: made.kind === 'webhook' ? 'whsec_c2FtcGxl' : null };
}

const request = vi.fn<Bridge['request']>(async (asked) => {
  const found = answer(asked);
  const isRefused = typeof found === 'object' && found !== null && 'code' in found;
  const missing = { code: 'sample.missing', detail: 'It is not there.', next_step: 'Go on.' };
  return {
    status: isRefused ? 403 : found ? 200 : 404,
    contentType: 'application/json',
    body: JSON.stringify(found ?? missing),
  };
});

beforeAll(() => {
  // jsdom has no `showModal`.
  HTMLDialogElement.prototype.showModal = function show() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
  window.scrollTo = () => undefined;
});

beforeEach(() => {
  localStorage.clear();
  sent.length = 0;
  window.nx = { request };
  channels = [];
  rules = [];
  messages = [];
  refusals = [];
  people = { has_list: false, people: [] };
  rights = undefined;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

function open(address = '/projects/messages') {
  window.location.hash = `#${address}`;
  render(<App />);
}

const button = (name: string | RegExp) => screen.findByRole('button', { name });
const press = async (name: string | RegExp) => fireEvent.click(await button(name));
const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

it('asks before it sends anything to a new address, and once more inside the network', async () => {
  refusals = ['projects.message_address_not_allowed', 'projects.message_address_inside'];
  open();
  await press('Add a channel');
  fireEvent.click(await screen.findByRole('radio', { name: 'Slack' }));
  type('Name', 'Claims');
  type('Address of the webhook', 'https://Hooks.example.com/services/secret');
  // The first one opened the dialog. This one is in its form.
  fireEvent.click(
    (await screen.findAllByRole('button', { name: 'Add the channel' }))[0] as Element,
  );

  const first = await screen.findByRole('alertdialog');
  expect(within(first).getByRole('heading').textContent).toContain('hooks.example.com:443');
  expect(first.textContent).not.toContain('secret');
  fireEvent.click(within(first).getByRole('button', { name: 'Allow and save' }));

  const second = await button('Allow this computer');
  fireEvent.click(second);
  expect(await screen.findByRole('heading', { name: 'Claims' })).toBeTruthy();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(sent.map(({ body }) => [body?.allow, body?.allow_internal])).toEqual([
    ['', false],
    ['hooks.example.com:443', false],
    ['hooks.example.com:443', true],
  ]);
});

it('keeps what was typed when somebody does not allow the address', async () => {
  refusals = ['projects.message_address_not_allowed'];
  open();
  await press('Add a channel');
  type('Name', 'Mail');
  type('Mail server', 'smtp.example.com');
  type('Sender', 'app@example.com');
  await press('Add the channel');
  const question = await screen.findByRole('alertdialog');
  expect(question.textContent).toContain('smtp.example.com:587');
  fireEvent.click(within(question).getByRole('button', { name: 'Cancel' }));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  expect((screen.getByLabelText('Mail server') as HTMLInputElement).value).toBe('smtp.example.com');
  expect(screen.getByText(/message_address_not_allowed\./)).toBeTruthy();
  expect(sent).toHaveLength(1);
});

it('shows the signing key once', async () => {
  open();
  await press('Add a channel');
  fireEvent.click(await screen.findByRole('radio', { name: 'Your own program' }));
  type('Name', 'Our program');
  type('Address of the webhook', 'https://program.example.com/in');
  await press('Add the channel');
  expect(await screen.findByText('whsec_c2FtcGxl')).toBeTruthy();
  await press('I have saved it');
  await waitFor(() => expect(screen.queryByText('whsec_c2FtcGxl')).toBeNull());
});

it('says at the field what is wrong, before it asks the engine', async () => {
  open();
  await press('Add a channel');
  type('Port', '0');
  type(/^User name/, 'app');
  await press('Add the channel');
  for (const words of [
    'Enter a name.',
    'Enter the name of the mail server.',
    'Enter a number from 1 to 65535.',
    'Enter one email address.',
    'Enter the password of this user.',
  ]) {
    expect(await screen.findByText(words)).toBeTruthy();
  }
  expect(sent).toEqual([]);
});

const stopped = channel({
  failing_since: '2026-12-25T09:00:00Z',
  is_stopped: true,
  error: 'Slack has switched this webhook off, or it was removed.',
  next_step: 'Make a new webhook there, and enter its address here.',
});

it('shows a channel that does not work on its page and in the settings', async () => {
  channels = [stopped, mail];
  open();
  expect(await screen.findByText(/^Slack has switched this webhook off/)).toBeTruthy();
  expect(screen.getByText('Stopped')).toBeTruthy();
  expect(screen.getByText(/What waits is not lost/)).toBeTruthy();
  expect(screen.getByText('Works')).toBeTruthy();
  cleanup();
  open('/settings');
  expect(await screen.findByText(/“Slack of the claims team” does not work now/)).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Open the messages' })).toBeTruthy();
});

it('sends a test message, for email to an address of your choice', async () => {
  channels = [channel(), mail];
  open();
  await press('Send a test message through Slack of the claims team');
  expect(await screen.findByText(/took the test message/)).toBeTruthy();
  await press('Send a test message through Mail server');
  type('Send it to', 'zoe@example.com');
  await press('Send a test message');
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent.map(({ body }) => body?.address)).toEqual(['', 'zoe@example.com']);
});

it('makes a rule for one person, with quiet hours', async () => {
  channels = [mail];
  open();
  await press('Add a rule');
  fireEvent.click(await screen.findByLabelText('Drift'));
  await press('Add the rule');
  expect(await screen.findByText('Enter one email address.')).toBeTruthy();
  type('Name of the person', 'Zoë (made up)');
  type('Email address', 'zoe@example.com');
  fireEvent.click(screen.getByLabelText('Quiet hours'));
  type('Quiet from', '22:00');
  type('Time zone', 'Europe/Berlin');
  await press('Add the rule');
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toEqual({
    channel_id: 'c2',
    project_id: null,
    person_id: null,
    person_name: 'Zoë (made up)',
    address: 'zoe@example.com',
    about: ['approval', 'failure', 'budget'],
    time_zone: 'Europe/Berlin',
    quiet_from: '22:00',
    quiet_until: '07:00',
    summary_at: null,
    is_on: true,
  });
});

it('takes people from the list on the team server', async () => {
  channels = [mail];
  people = {
    has_list: true,
    people: [
      { id: 'dana', name: 'Dana (made up)', email: 'dana@example.com' },
      { id: 'ben', name: 'Ben (made up)', email: null },
    ],
  };
  open();
  await press('Add a rule');
  const list = await screen.findByLabelText('Person');
  expect(screen.queryByLabelText('Email address')).toBeNull();
  const ben = within(list).getByRole('option', { name: 'Ben (made up) (no email address)' });
  expect((ben as HTMLOptionElement).disabled).toBe(true);
  fireEvent.change(list, { target: { value: 'dana' } });
  await press('Add the rule');
  await waitFor(() => expect(sent[0]?.body?.person_id).toBe('dana'));
});

it('sends a message again only when somebody says so', async () => {
  channels = [channel()];
  messages = [message(), message({ id: 'm2', state: 'sent', summary: 'Sent one', error: null })];
  open();
  fireEvent.click(await screen.findByLabelText(/Only those that did not arrive/));
  await waitFor(() => expect(screen.queryByText('Sent one')).toBeNull());
  fireEvent.click(await screen.findByText('Nx FineTuningApp: 1 failure'));
  expect(await screen.findByText(/so that nobody gets it twice/)).toBeTruthy();
  await press('Send again');
  await waitFor(() => expect(sent[0]?.path).toBe('/api/v1/projects/messages/sent/m1/again'));
});

it('is for admins of the whole team server', async () => {
  rights = { everywhere: [], projects: [{ project_id: 'p1', rights: ['look', 'build'] }] };
  open();
  expect(await screen.findByText('An admin sets up the messages')).toBeTruthy();
  expect(screen.queryByRole('link', { name: 'Messages' })).toBeNull();
  expect(request.mock.calls.some(([one]) => one.path.includes('/messages/'))).toBe(false);
});

it('says in words when a message comes and how a channel does', () => {
  expect(aboutWords(rule())).toBe('Approvals, budgets');
  expect(aboutWords(rule({ about: [...ABOUTS] }))).toBe('Everything');
  expect(when(rule())).toBe('At once');
  expect(when(rule({ quiet_from: '22:00', quiet_until: '07:00' }))).toContain('22:00 to 07:00');
  expect(when(rule({ summary_at: '08:00' }))).toBe('One summary a day at 08:00 (Europe/Berlin)');
  expect(channelState(channel({ is_on: false, is_stopped: true })).words).toBe('Off');
  expect(channelState(channel({ last_sent_at: null })).words).toBe('Not tried yet');
});

it.each([
  ['https://Hooks.Example.com/a/b?c', 'hooks.example.com:443'],
  ['http://127.0.0.1:0808/x', '127.0.0.1:808'],
  ['https://me:pass@example.com', 'example.com:443'],
  ['https://[::1]:8443/', '[::1]:8443'],
  ['example.com', ''],
  ['ftp://example.com', ''],
  ['https://', ''],
])('reads the place of %s', (address, place) => {
  expect(placeOf(address)).toBe(place);
});
