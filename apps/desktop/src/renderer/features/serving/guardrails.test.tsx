import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { GuardrailsScreen } from './GuardrailsScreen';
import type { GuardRule, LineGuardrails } from './words';

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

const LINE = '01900000-0000-7000-8000-000000000003';
const API = `/api/v1/serving/lines/${LINE}/guardrails`;

const weapons: GuardRule = {
  id: 'weapons',
  name: 'No weapons',
  kind: 'words',
  applies_to: ['question', 'answer'],
  action: 'block',
  enabled: true,
  words: ['bomb', 'explos*', 'grenade', 'mine'],
  pattern: '',
  ignore_case: false,
  question: '',
};
const advice: GuardRule = {
  ...weapons,
  id: 'advice',
  name: 'No legal advice',
  kind: 'model',
  applies_to: ['question'],
  action: 'warn',
  words: [],
  question: 'Does the text ask for legal advice?',
  model_id: 'small',
};

const LINE_NOW: LineGuardrails = {
  line_id: LINE,
  line_name: 'Expenses',
  is_live: true,
  settings: {
    mode: 'test',
    when_check_fails: 'closed',
    message: 'This was stopped.',
    rules: [weapons, advice],
  },
  revision: 3,
  changed_at: '2026-12-25T09:00:00Z',
  changed_by: 'Ada',
  small_models: [{ model_id: 'small', state: 'ready' }],
};

const speed = (p50_ms: number, p95_ms: number, requests: number) => ({ p50_ms, p95_ms, requests });
const event = {
  rule_name: 'No weapons',
  direction: 'answer',
  action: 'block',
  is_test: true,
  failed: false,
};
const ACTIVITY = {
  since: '2026-12-24T10:00:00Z',
  until: '2026-12-25T10:00:00Z',
  rules: [{ ...event, rule_id: 'weapons', requests: 7, last_at: '2026-12-25T09:30:00Z' }],
  latest: [
    { ...event, at: '2026-12-25T09:30:00Z', version_name: 'v2', request_id: 'req-1', count: 2 },
    {
      ...event,
      at: '2026-12-25T09:20:00Z',
      version_name: 'v2',
      request_id: 'req-0',
      count: 1,
      is_test: false,
      failed: true,
    },
  ],
  added_first: speed(4, 12, 40),
  added_total: speed(21, 130, 41),
};

const MODELS = {
  items: [
    { id: 'large', name: 'Large model', kind: 'open_weights', parameters: 7e9, files: 'here' },
    { id: 'small', name: 'Small model', kind: 'open_weights', parameters: 6e8, files: 'not_here' },
    { id: 'far', name: 'Far away', kind: 'hosted', parameters: null, files: null },
  ],
};

type Call = { method: string; path: string; body?: unknown };
let calls: Call[];
let shown: LineGuardrails;
let answers: Record<string, { status: number; body: unknown }>;

beforeEach(() => {
  calls = [];
  shown = LINE_NOW;
  answers = {};
  window.nx = {
    request: async ({ method, path, body }: { method: string; path: string; body?: string }) => {
      const sent = body ? JSON.parse(body) : undefined;
      calls.push({ method, path, body: sent });
      let reply = answers[method] ?? { status: 200, body: null };
      if (method === 'GET') {
        const is = path.startsWith('/api/v1/catalogue')
          ? MODELS
          : path.includes('/activity')
            ? ACTIVITY
            : shown;
        reply = { status: 200, body: is };
      } else if (method === 'PUT' && !answers['PUT']) {
        shown = { ...shown, settings: sent.settings, revision: sent.revision + 1 };
        reply = { status: 200, body: shown };
      }
      return {
        status: reply.status,
        contentType: reply.status >= 400 ? 'application/problem+json' : 'application/json',
        body: JSON.stringify(reply.body),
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
      <GuardrailsScreen params={{ lineId: LINE }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
const saved = () => calls.filter((call) => call.method === 'PUT').map((call) => call.body);
const button = (name: string) => screen.findByRole('button', { name });
const fill = (label: string, value: string) =>
  fireEvent.change(within(screen.getByRole('dialog')).getByLabelText(label), { target: { value } });

it('shows the rules, what they would have done, and the time that they add', async () => {
  open();
  const rules = await screen.findByRole('grid', { name: 'Rules' });
  within(rules).getByText('bomb, explos*, grenade and 1 more');
  within(rules).getByText('Questions and answers');
  await within(rules).findByText('Does the text ask for legal advice? (Small model)');
  const what = await screen.findByRole('grid', { name: 'What each rule did' });
  within(what).getByText('Would have been stopped');
  within(what).getByText('7');
  screen.getByText('p50 4 ms, p95 12 ms, of 40 answers');
  screen.getByText('p50 21 ms, p95 0.13 s, of 41 answers');
});

it('switches from the test to the real thing', async () => {
  open();
  fireEvent.click(await screen.findByLabelText('On'));
  fireEvent.click(await button('Save'));
  await waitFor(() => expect(saved()).toHaveLength(1));
  expect(saved()[0]).toEqual({ settings: { ...LINE_NOW.settings, mode: 'on' }, revision: 3 });
  await screen.findByText(/does what it says/, { selector: 'p' });
});

it('adds a rule with words, and keeps the others', async () => {
  open();
  fireEvent.click(await button('Add a rule'));
  fireEvent.click(await button('Save the rule'));
  await screen.findByText('Give the rule a name.');
  screen.getByText('Write at least one word.');
  expect(saved()).toEqual([]);
  fill('Name', 'No prices of others');
  fill('Words', 'Acme price\n\n  rebate* ');
  fill('Looks at', 'answer');
  fill('Then', 'redact');
  fireEvent.click(await button('Save the rule'));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const { settings } = saved()[0] as LineGuardrails;
  expect(settings.rules.map((it) => it.name)).toEqual([
    'No weapons',
    'No legal advice',
    'No prices of others',
  ]);
  expect(settings.rules[2]).toMatchObject({
    kind: 'words',
    words: ['Acme price', 'rebate*'],
    applies_to: ['answer'],
    action: 'redact',
    enabled: true,
  });
});

it('offers small models first and no hosted ones, and cannot remove words with a model', async () => {
  open();
  fireEvent.click(await button('Add a rule'));
  fill('Then', 'redact');
  fill('What it finds', 'model');
  const dialog = within(screen.getByRole('dialog'));
  const models = dialog.getByLabelText('Small model');
  await within(models).findByText(/Large model/);
  expect(
    within(models)
      .getAllByRole('option')
      .slice(-2)
      .map((it) => it.textContent),
  ).toEqual([
    'Small model, 600M parameters, not on this computer yet',
    'Large model, 7B parameters',
  ]);
  const then = dialog.getByLabelText('Then') as HTMLSelectElement;
  expect(then.value).toBe('block');
  expect(within(then).queryByText('Remove the words')).toBeNull();
});

it('says in the dialog what the engine refuses', async () => {
  answers['PUT'] = {
    status: 422,
    body: {
      title: 'The request is not valid',
      status: 422,
      code: 'serving.guardrail_rule',
      detail: 'The rule “Numbers”: the pattern cannot be read.',
      next_step: 'Correct the rule.',
    },
  };
  open();
  fireEvent.click(await button('Add a rule'));
  fill('Name', 'Numbers');
  fill('What it finds', 'pattern');
  fill('Pattern', '[0-9');
  fireEvent.click(await button('Save the rule'));
  await within(screen.getByRole('dialog')).findByText(/the pattern cannot be read/);
});

it('tries a rule that is not saved yet', async () => {
  answers['POST'] = {
    status: 200,
    body: {
      stopped: true,
      text_after: 'This was stopped.',
      hits: [
        { rule_id: 'x', rule_name: 'Codes', action: 'block', failed: false, found: ['PRJ-1'] },
      ],
    },
  };
  open();
  fireEvent.click(await button('Add a rule'));
  fill('Name', 'Codes');
  fill('Words', 'PRJ-1');
  fill('Text to try', 'What is PRJ-1?');
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Try it' }));
  await screen.findByText('The text would be stopped.');
  screen.getByText(/Found: “PRJ-1”/);
  const tried = calls.find((call) => call.method === 'POST');
  expect(tried?.path).toBe(`${API}/try`);
  expect(tried?.body).toMatchObject({ settings: { rules: [{ words: ['PRJ-1'] }] } });
  // The result belongs to the old text.
  fill('Text to try', 'What is PRJ-2?');
  expect(screen.queryByText('The text would be stopped.')).toBeNull();
  expect(saved()).toEqual([]);
});

it('removes a rule only after a question', async () => {
  open();
  fireEvent.click(await button('Remove “No weapons”'));
  fireEvent.click(await button('Remove it'));
  await waitFor(() => expect(saved()).toHaveLength(1));
  expect((saved()[0] as LineGuardrails).settings.rules).toEqual([advice]);
});

it('says strongly that nothing goes through while the small model does not run', async () => {
  shown = {
    ...LINE_NOW,
    settings: { ...LINE_NOW.settings, mode: 'on' },
    small_models: [
      {
        model_id: 'small',
        state: 'failed',
        reason: 'There is no memory left.',
        next_step: 'Stop one.',
      },
    ],
  };
  open();
  await screen.findByText(/does not run. There is no memory left/);
  screen.getByText(/every request that needs this check is stopped/);
});

it('tells that a check did not work', async () => {
  open();
  await screen.findByRole('grid', { name: 'The latest requests' });
  screen.getByText('Not checked, and it was stopped');
});

it('begins with a hint when there is no rule', async () => {
  shown = { ...LINE_NOW, settings: { ...LINE_NOW.settings, rules: [] }, small_models: [] };
  open();
  await screen.findByText('No rules yet');
  screen.getByText(/There is no rule yet, so nothing is checked/);
  screen.getByText('Add a rule first.');
});
