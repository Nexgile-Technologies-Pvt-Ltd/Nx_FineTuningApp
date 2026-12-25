import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { CatalogueScreen } from './CatalogueScreen';
import { ModelScreen } from './ModelScreen';
import { RulesScreen } from './RulesScreen';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

// Every model, name and number in this file is made up.
const row = {
  id: 'sample-open',
  name: 'Sample Open 8B',
  kind: 'open_weights',
  use: 'chat',
  publisher: 'Sample Publisher',
  origin_country: 'FR',
  parameters: 8_100_000_000,
  context_length: 32_768,
  download_bytes: 16_000_000_000,
  licence: 'Sample-1.0',
  licence_class: 'permissive',
  blocked_because: null,
  runs_here: { result: 'yes', reason: 'Sample estimate.', needed_bytes: 5_000_000_000 },
  sample_data: true,
};
const facets = { licences: ['Sample-1.0'], publishers: ['Sample Publisher'], origins: ['FR'] };

function fact(value: unknown) {
  return { value, source_url: 'https://example.com/fact', read_on: '2026-12-25', note: null };
}

function decision(purpose: string, code = 'allowed', more = {}) {
  return {
    allowed: code === 'allowed',
    code,
    model_id: 'sample-locked',
    purpose,
    reason: code === 'allowed' ? 'The terms allow it.' : 'Sample terms bar training on output.',
    next_step: code === 'allowed' ? '' : 'Attach a legal approval, or pick an open teacher.',
    terms_name: 'Sample service terms',
    terms_version: 'effective 2026-01-01',
    terms_url: 'https://example.com/terms',
    terms_read_on: '2026-12-25',
    approval_id: null,
    approved_by: null,
    approval_ends_on: null,
    unconfirmed_conditions: [],
    warnings: [],
    note: 'This is not legal advice.',
    ...more,
  };
}

const terms = {
  name: 'Sample service terms',
  licence_class: 'restricted',
  version: 'effective 2026-01-01',
  url: 'https://example.com/terms',
  read_on: '2026-12-25',
  summary: 'They bar training on output.',
  conditions: [],
};
const locked = {
  id: 'sample-locked',
  name: 'Sample Locked',
  kind: 'hosted',
  use: 'chat',
  provider: 'sample',
  publisher: fact('Sample Publisher'),
  origin_country: fact('FR'),
  parameters: { value: null, source_url: null, read_on: null, note: null },
  active_parameters: { value: null, source_url: null, read_on: null, note: null },
  context_length: fact(200_000),
  max_output_tokens: fact(null),
  download_bytes: fact(null),
  gpu_need: fact(null),
  trained_on_restricted_output: fact(null),
  retires_on: fact(null),
  terms: [terms],
  further_terms: [],
  repository: null,
  revision: null,
  aliases: [],
  chain: [
    {
      model_id: 'sample-locked',
      model_name: 'Sample Locked',
      weights_licence: terms,
      code_licence: null,
    },
  ],
  runs_here: { result: 'no', reason: 'It runs only at its provider.', needed_bytes: null },
  decisions: [
    decision('base', 'no_weights'),
    decision('teacher', 'approval_needed'),
    decision('judge_shaping', 'approval_needed'),
    decision('judge_reporting'),
  ],
  approvals: [],
  sample_data: true,
};

type Answer = [status: number, body: unknown];

/** Play the engine. The key is the method and the path without the query. */
function playEngine(
  answers: Record<string, (sent: string | null, query: URLSearchParams) => Answer>,
) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const [plain, query] = path.split('?');
    const answer = answers[`${method} ${plain?.replace('/api/v1/catalogue', '')}`];
    const [status, value] = answer?.(body, new URLSearchParams(query)) ?? [
      404,
      { code: 'test.no_answer', detail: `${method} ${path}`, next_step: 'Add an answer.' },
    ];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request } as unknown as Bridge;
  return request;
}

afterEach(() => {
  cleanup();
  window.nx = undefined as never;
});

function show(element: React.ReactNode) {
  return render(<MemoryRouter>{element}</MemoryRouter>);
}

const LIST = { items: [row], released_on: '2026-12-25', blocked_count: 1 };

it('lists the models with their facts and the date of the list', async () => {
  playEngine({ 'GET /models': () => [200, LIST], 'GET /facets': () => [200, facets] });
  show(<CatalogueScreen />);
  await screen.findByText('Sample Open 8B');
  screen.getByText('8.1 billion');
  screen.getByText('32,768 tokens');
  screen.getByText(/Dec 25, 2026/);
  screen.getByText('1 model is blocked by a rule.');
});

it('sends the filters, and offers to clear them when nothing fits', async () => {
  const queries: URLSearchParams[] = [];
  playEngine({
    'GET /facets': () => [200, facets],
    'GET /models': (_, query) => {
      queries.push(query);
      return [200, { ...LIST, items: query.get('licence') ? [] : [row] }];
    },
  });
  show(<CatalogueScreen />);
  await screen.findByRole('option', { name: 'Sample-1.0' });
  fireEvent.change(screen.getByLabelText('Licence'), { target: { value: 'Sample-1.0' } });
  fireEvent.click(screen.getByLabelText('Runs on this computer'));
  await screen.findByText('No model matches these filters');
  expect(queries.at(-1)?.get('licence')).toBe('Sample-1.0');
  expect(queries.at(-1)?.get('runs_on_this_computer')).toBe('true');
  fireEvent.click(screen.getByRole('button', { name: 'Clear the filters' }));
  await screen.findByText('Sample Open 8B');
});

function showLocked() {
  show(<ModelScreen params={{ id: 'sample-locked' }} query={new URLSearchParams()} />);
}

it('explains each refusal with a link to the terms, and says it is not legal advice', async () => {
  playEngine({ 'GET /models/sample-locked': () => [200, locked] });
  showLocked();
  const teacher = await screen.findByRole('group', { name: 'Teacher: not allowed' });
  within(teacher).getByText('Sample terms bar training on output.');
  within(teacher).getByText('Attach a legal approval, or pick an open teacher.');
  const link = within(teacher).getByRole('link');
  expect(link.getAttribute('href')).toBe('https://example.com/terms');
  screen.getByRole('region', { name: 'Judge that only reports' });
  screen.getByText(/It is not legal advice/);
  expect(screen.getAllByText('unknown').length).toBeGreaterThan(0);
});

it('asks for a confirmation before an approval counts', async () => {
  const sent: Record<string, unknown>[] = [];
  playEngine({
    'GET /models/sample-locked': () => [200, locked],
    'POST /approvals/statement': () => [200, { text: 'I have read “approval.pdf”.' }],
    'POST /approvals': (body) => {
      sent.push(JSON.parse(body ?? '{}'));
      return [201, {}];
    },
  });
  showLocked();
  fireEvent.click(await screen.findByRole('button', { name: 'Attach a legal approval' }));
  const file = new File(['Sample'], 'approval.pdf');
  const input = document.querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) throw new Error('There is no place for a file.');
  fireEvent.change(input, { target: { files: [file] } });
  fireEvent.change(screen.getByLabelText('Approved by'), { target: { value: 'Sample Counsel' } });
  fireEvent.change(screen.getByLabelText('Your name'), { target: { value: 'Sample Admin' } });
  fireEvent.change(screen.getByLabelText('Counts from'), { target: { value: '2027-01-01' } });
  fireEvent.change(screen.getByLabelText('Counts until'), { target: { value: '2027-06-30' } });
  fireEvent.click(screen.getByRole('button', { name: 'Check the approval' }));
  const sentence = await screen.findByLabelText('I have read “approval.pdf”.');
  expect(sent).toHaveLength(0);
  fireEvent.click(sentence);
  fireEvent.click(screen.getByRole('button', { name: 'Attach the approval' }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]).toMatchObject({
    document_name: 'approval.pdf',
    document_base64: btoa('Sample'),
    confirmed_statement: 'I have read “approval.pdf”.',
    ends_on: '2027-06-30',
  });
});

const rule = {
  id: 'default-sample',
  effect: 'block',
  field: 'model',
  value: 'sample-open',
  reason: 'A sample reason.',
  scope_kind: 'workspace',
  scope_id: null,
  created_at: null,
  built_in: true,
  lifted: false,
};

it('shows which model lines a new rule affects before it is saved', async () => {
  const affected = [
    {
      line_id: 'line-1',
      line_name: 'Sample line',
      model_id: 'sample-open',
      purpose: 'base',
      before: 'allowed',
      after: 'blocked_by_rule',
    },
  ];
  const saved: Record<string, unknown>[] = [];
  playEngine({
    'GET /rules': () => [200, [rule]],
    'GET /facets': () => [200, facets],
    'GET /models': () => [200, LIST],
    'POST /rules/preview': () => [200, { rule, affected }],
    'POST /rules': (body) => {
      saved.push(JSON.parse(body ?? '{}'));
      return [201, { rule, affected }];
    },
  });
  show(<RulesScreen />);
  await screen.findByText('A sample reason.');
  fireEvent.click(screen.getByRole('button', { name: 'Add rule' }));
  const dialog = await screen.findByRole('dialog', { hidden: true });
  const inside = within(dialog);
  fireEvent.change(await inside.findByLabelText('By'), { target: { value: 'origin' } });
  fireEvent.change(inside.getByLabelText('Country of origin'), { target: { value: 'FR' } });
  await inside.findByText(/Sample line: sample-open as base model is now refused/);
  expect(saved).toHaveLength(0);
  fireEvent.change(inside.getByLabelText('Reason'), { target: { value: 'Our policy.' } });
  fireEvent.click(inside.getByRole('button', { name: 'Add rule', hidden: true }));
  await screen.findByText('The rule was changed, and the activity log has it.');
  expect(saved).toEqual([
    {
      effect: 'block',
      field: 'origin',
      value: 'FR',
      reason: 'Our policy.',
      scope: { kind: 'workspace', id: null },
    },
  ]);
});

it('says what went wrong and offers another try', async () => {
  playEngine({
    'GET /rules': () => [
      503,
      { code: 'core.not_available', detail: 'The workspace is locked.', next_step: 'Unlock it.' },
    ],
  });
  show(<RulesScreen />);
  await screen.findByText('The workspace is locked.');
  screen.getByRole('button', { name: 'Try again' });
});
