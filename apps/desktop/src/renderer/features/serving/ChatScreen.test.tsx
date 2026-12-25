import {
  cleanup,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { OpenPathsContext } from '../../app/open-paths';
import { ChatScreen } from './ChatScreen';
import type { Chat, ChatAnswer } from './words';

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
  Element.prototype.scrollIntoView ??= () => {};
});

const VERSION = '01900000-0000-7000-8000-000000000002';
const CHAT = '01900000-0000-7000-8000-000000000009';
const LINE = '01900000-0000-7000-8000-000000000003';
const PROJECT = '01900000-0000-7000-8000-000000000004';
const SET = '01900000-0000-7000-8000-000000000005';
const DRAFT = '01900000-0000-7000-8000-000000000006';

const answer = (text: string, more: Partial<ChatAnswer> = {}): ChatAnswer => ({
  state: 'complete',
  text,
  step: null,
  reason: null,
  next_step: null,
  first_word_ms: 200,
  duration_ms: 1500,
  output_tokens: 12,
  ...more,
});

const quiet: Chat = {
  id: CHAT,
  version_id: VERSION,
  line_id: LINE,
  project_id: PROJECT,
  tuned: { name: 'v3', state: 'ready', precision: '4 bit' },
  base: { name: 'Made-up base 4B', state: 'ready', precision: '4 bit' },
  one_by_one: false,
  is_training: false,
  is_writing: false,
  turns: [],
};

const asked: Chat = {
  ...quiet,
  turns: [
    { question: 'What is the limit?', tuned: answer('50 euros'), base: answer('It depends') },
  ],
};

type Reply = { status?: number; body: unknown };
type Call = { method: string; path: string; body?: unknown };
let calls: Call[];
let chat: Chat;
let replies: Record<string, (call: Call) => Reply>;

beforeEach(() => {
  calls = [];
  chat = quiet;
  const base = '/api/v1/serving/chats';
  replies = {
    [`POST ${base}`]: () => ({ status: 201, body: chat }),
    [`GET ${base}/${CHAT}`]: () => ({ body: chat }),
    [`DELETE ${base}/${CHAT}`]: () => ({ status: 204, body: null }),
    [`GET /api/v1/registry/versions/${VERSION}`]: () => ({ body: { line_name: 'Expenses' } }),
  };
  window.nx = {
    request: async ({ method, path, body }: { method: string; path: string; body?: string }) => {
      const call = { method, path, body: body ? JSON.parse(body) : undefined };
      calls.push(call);
      const reply = replies[`${method} ${path.split('?')[0]}`]?.(call);
      if (!reply) throw new Error(`Nobody answers ${method} ${path}`);
      const { status = 200, body: made } = reply;
      return {
        status,
        contentType: status >= 400 ? 'application/problem+json' : 'application/json',
        body: made === null ? '' : JSON.stringify(made),
      };
    },
  } as unknown as Bridge;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
  vi.unstubAllGlobals();
});

const open = (query = `version=${VERSION}`) =>
  render(
    <MemoryRouter>
      <OpenPathsContext.Provider value={new Set(['/evaluation', '/datasets'])}>
        <ChatScreen params={{}} query={new URLSearchParams(query)} />
      </OpenPathsContext.Provider>
    </MemoryRouter>,
  );
const sent = (method: string, end: string) =>
  calls.filter((call) => call.method === method && call.path.endsWith(end));
const button = (name: string) => screen.findByRole('button', { name });
const fill = (label: RegExp | string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

it('opens the chat by itself, says that it is a test, and closes it on leaving', async () => {
  const shown = open();
  expect(await screen.findByRole('heading', { name: 'Test chat: Expenses, v3' })).toBeTruthy();
  expect(screen.getByText('Test, not released')).toBeTruthy();
  expect(sent('POST', '/chats')[0]?.body).toEqual({ version_id: VERSION });
  shown.unmount();
  await waitFor(() => expect(sent('DELETE', CHAT)).toHaveLength(1));
});

it('closes the chat also when the person leaves before it is open', async () => {
  open().unmount();
  await waitFor(() => expect(sent('DELETE', CHAT)).toHaveLength(1));
});

it('asks both with one question and the same settings, and can stop them', async () => {
  const path = `/api/v1/serving/chats/${CHAT}`;
  replies[`POST ${path}/questions`] = () => {
    const open = answer('', { state: 'waiting', first_word_ms: null, duration_ms: null });
    chat = {
      ...quiet,
      is_writing: true,
      turns: [{ question: 'Hi', tuned: { ...open, state: 'writing', text: 'Well,' }, base: open }],
    };
    return { status: 202, body: chat };
  };
  replies[`POST ${path}/stop`] = () => {
    const stopped = answer('Well,', { state: 'stopped' });
    chat = {
      ...quiet,
      turns: [{ question: 'Hi', tuned: stopped, base: { ...stopped, text: '' } }],
    };
    return { body: chat };
  };
  open();
  await button('Ask both models');
  fill('Question', 'Hi');
  fill(/^Longest answer/, '128');
  fireEvent.keyDown(screen.getByLabelText('Question'), { key: 'Enter', ctrlKey: true });
  const tuned = await screen.findByRole('article', { name: 'Answer: Tuned version' });
  expect(sent('POST', '/questions')[0]?.body).toEqual({
    question: 'Hi',
    instruction: null,
    longest_answer: 128,
    temperature: 0,
  });
  expect(within(tuned).getByText('Writing')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Save as test case' })).toBeNull();
  fireEvent.click(await button('Stop both answers'));
  expect(await screen.findAllByText('You stopped it')).toHaveLength(2);
  expect(within(tuned).getByText('Well,')).toBeTruthy();
});

it('shows code and links as text, and never runs them', async () => {
  const nasty = '<img src=x onerror="alert(1)"> [here](https://example.com) <script>go()</script>';
  chat = {
    ...quiet,
    turns: [{ question: 'x', tuned: answer(nasty), base: answer('**bold**') }],
  };
  open();
  const said = await screen.findByText(nasty);
  expect(said.children).toHaveLength(0);
  expect(document.querySelector('.sv-answer img, .sv-answer script, .sv-answer a')).toBeNull();
  expect(screen.getByText('**bold**')).toBeTruthy();
});

it('puts the mark into everything that is copied', async () => {
  const writeText = vi.fn(async (_: string) => {});
  vi.stubGlobal('navigator', { ...window.navigator, clipboard: { writeText } });
  chat = asked;
  open();
  const tuned = await screen.findByRole('article', { name: 'Answer: Tuned version' });
  await screen.findByRole('heading', { name: /Expenses/ });
  fireEvent.click(within(tuned).getByRole('button', { name: 'Copy' }));
  expect(writeText).toHaveBeenCalledWith(
    '[Test, not released: Tuned version Expenses, v3]\n50 euros',
  );

  // The same for text that somebody marks by hand.
  const text = within(tuned).getByText('50 euros');
  window.getSelection()?.selectAllChildren(text);
  const setData = vi.fn();
  const copy = createEvent.copy(text, { clipboardData: { setData } });
  fireEvent(text, copy);
  expect(setData).toHaveBeenCalledWith(
    'text/plain',
    '[Test, not released: Tuned version Expenses, v3]\n50 euros',
  );
  expect(copy.defaultPrevented).toBe(true);
});

it('warns about a training run and about models that take turns', async () => {
  chat = {
    ...quiet,
    is_training: true,
    one_by_one: true,
    base: { name: 'Made-up base 4B', state: 'stopped' },
  };
  open();
  expect(await screen.findByText('A training run uses this computer now.')).toBeTruthy();
  expect(screen.getByText('Both models do not fit into memory at the same time.')).toBeTruthy();
  expect(screen.getByText('Loads when it is its turn')).toBeTruthy();
});

it('says what to do with a model that cannot run here', async () => {
  replies['POST /api/v1/serving/chats'] = () => ({
    status: 422,
    body: {
      type: 'about:blank',
      title: 'Not supported',
      status: 422,
      code: 'serving.not_supported',
      detail: 'llama.cpp cannot run models of the type “made_up”.',
      next_step: 'Use a Linux GPU server for it.',
    },
  });
  open();
  expect(await screen.findByText(/cannot run models of the type/)).toBeTruthy();
  expect(screen.getByText(/Use a Linux GPU server/)).toBeTruthy();
});

it('keeps the answers of a chat that has ended, and can start a new one', async () => {
  chat = { ...asked, is_writing: true };
  open();
  await screen.findByText('50 euros');
  replies[`GET /api/v1/serving/chats/${CHAT}`] = () => ({
    status: 404,
    body: {
      status: 404,
      code: 'serving.chat_not_found',
      detail: 'This chat is closed.',
      next_step: '',
    },
  });
  await screen.findByText('This chat has ended, and its memory is free again.');
  expect(screen.getByText('50 euros')).toBeTruthy();
  chat = quiet;
  fireEvent.click(await button('Start a new chat'));
  await waitFor(() => expect(sent('POST', '/chats')).toHaveLength(2));
});

it('saves a test case, and finds that the training data has it too', async () => {
  chat = asked;
  const set = { id: SET, name: 'Limits', version: 4, kind: 'frozen' };
  replies['GET /api/v1/evaluation/test-sets'] = () => ({
    body: { items: [{ test_set: set }, { test_set: { ...set, id: 's', kind: 'safety' } }] },
  });
  replies[`POST /api/v1/evaluation/test-sets/${SET}/versions`] = () => ({ status: 201, body: {} });
  replies[`GET /api/v1/evaluation/test-sets/${SET}`] = () => ({ body: { overlapping_cases: 1 } });
  open();
  fireEvent.click(await button('Save as test case'));
  const dialog = await screen.findByRole('dialog', { name: 'Save as test case' });
  await within(dialog).findByRole('option', { name: 'Limits' });
  expect(within(dialog).getAllByRole('option')).toHaveLength(1); // Not the safety set.
  fireEvent.change(within(dialog).getByLabelText(/^Right answer/), { target: { value: '60' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save test case' }));
  expect(
    await within(dialog).findByText(/The training data has the same text as one case/),
  ).toBeTruthy();
  expect(sent('POST', '/versions')[0]?.body).toMatchObject({
    base_version: 4,
    put_in_use: true,
    add: [{ question: 'What is the limit?', reference: '60', history: [] }],
  });
});

it('saves a training example, and says whose answer it is', async () => {
  chat = asked;
  const draft = { id: DRAFT, dataset_name: 'Rules', number: 2, state: 'draft', kinds: [] };
  replies['GET /api/v1/datasets/versions'] = () => ({
    body: { items: [draft, { ...draft, id: 'f', state: 'frozen', number: 1 }] },
  });
  const path = `/api/v1/serving/chats/${CHAT}/turns/0/example`;
  replies[`POST ${path}`] = () => ({ status: 204, body: null });
  open();
  fireEvent.click(await button('Save as training example'));
  const dialog = await screen.findByRole('dialog', { name: 'Save as training example' });
  fireEvent.click(await within(dialog).findByLabelText('The answer of the base model'));
  const good = within(dialog).getByLabelText(/^Good answer/) as HTMLTextAreaElement;
  expect(good.value).toBe('It depends');
  fireEvent.change(good, { target: { value: 'It depends on the trip' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save training example' }));
  expect(await within(dialog).findByText('Saved in the draft of the dataset.')).toBeTruthy();
  expect(sent('POST', '/example')[0]?.body).toEqual({
    dataset_version_id: DRAFT,
    answer: 'It depends on the trip',
    source: 'base',
  });
});

it('lets the person choose a version when none is named', async () => {
  replies['GET /api/v1/registry/versions'] = () => ({
    body: {
      items: [
        { id: VERSION, name: 'v3', line_name: 'Expenses', base_name: 'Base', health: 'ok' },
        { id: 'v2', name: 'v2', line_name: 'Expenses', base_name: 'Base', health: 'damaged' },
        { id: 'v1', name: 'v1', line_name: 'Expenses', base_name: 'Base', health: 'deleted' },
      ],
    },
  });
  open('');
  const usable = await screen.findByRole('option', { name: 'Expenses, v3 (Base)' });
  expect((usable as HTMLOptionElement).disabled).toBe(false);
  for (const name of [/v2 \(Base\).*damaged/, /v1 \(Base\).*its files were deleted/]) {
    expect((screen.getByRole('option', { name }) as HTMLOptionElement).disabled).toBe(true);
  }
  expect(calls.every((call) => call.method === 'GET')).toBe(true);
});
