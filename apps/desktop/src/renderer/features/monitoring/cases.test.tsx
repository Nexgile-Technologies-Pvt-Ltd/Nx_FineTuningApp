import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { type MyRights, RightsProvider } from '../../app/rights';
import { CasesScreen } from './CasesScreen';
import { type CaseWatch, pieces, type Suggestion } from './cases';

const LINE = '01900000-0000-7000-8000-000000000011';
const PROJECT = '01900000-0000-7000-8000-000000000001';
const HOTEL = '01900000-0000-7000-8018-000000000051';
const MODEL = 'sample/judge';

const hotel: Suggestion = {
  id: HOTEL,
  line_id: LINE,
  test_set_id: '01900000-0000-7000-8000-000000000061',
  test_set_name: 'Travel rules',
  case_key: 'c1',
  kind: 'change',
  rank: 'answer',
  why: ['The answer says “120”. The document now says “150”.'],
  question: 'How much is a hotel night?',
  reference: 'At most 120 euros a night.',
  slice: 'Amounts',
  is_critical: true,
  passages: [
    {
      document_id: 'd1',
      document_name: 'Sample travel policy.pdf',
      old_text: 'Hotels.\nA night costs at most 120 euros. Breakfast is included.',
      new_text: 'Hotels.\nA night costs at most 150 euros. Breakfast is included.',
      page: 4,
      old_sentences: ['A night costs at most 120 euros.'],
      new_sentences: ['A night costs at most 150 euros.'],
      detail: '',
    },
  ],
  draft: {
    question: 'How much is a hotel night?',
    reference: 'At most 150 euros a night.',
    suggested_by: null,
    detail: 'The new number was put in.',
  },
  writing_with: null,
  draft_problem: null,
  state: 'open',
  found_at: '2026-12-03T09:00:00Z',
};

const gone: Suggestion = {
  ...hotel,
  id: '01900000-0000-7000-8018-000000000052',
  case_key: 'c2',
  kind: 'remove',
  question: 'Who gets a company phone?',
  reference: 'Everybody in sales.',
  why: ['The passage behind the answer is gone.'],
  is_critical: false,
  draft: null,
  passages: [
    {
      document_id: 'd1',
      document_name: 'Sample travel policy.pdf',
      old_text: 'Everybody in sales gets a phone.',
      new_text: null,
      page: null,
      old_sentences: [],
      new_sentences: [],
      detail: '',
    },
  ],
};

const wording: Suggestion = {
  ...hotel,
  id: '01900000-0000-7000-8018-000000000053',
  case_key: 'c3',
  rank: 'wording',
  question: 'Which class on a train?',
  draft: null,
};

const rule: Suggestion = {
  ...hotel,
  id: '01900000-0000-7000-8018-000000000054',
  case_key: null,
  kind: 'add',
  rank: 'check',
  question: null,
  reference: null,
  slice: null,
  is_critical: false,
  draft: null,
  why: ['This rule is new, and no case asks for it.'],
};

const watch: CaseWatch = {
  line_id: LINE,
  looked_at: '2026-12-03T09:00:00Z',
  problem: null,
  to_decide: 0,
  only_wording: 0,
  new_rules: 0,
  to_apply: 0,
  blind_cases: 0,
  not_compared: [],
};

type Bridge = NonNullable<Window['nx']>;
type Answers = Record<string, [number, unknown]>;

function playEngine(
  items: readonly Suggestion[],
  options: { watch?: Partial<CaseWatch>; answers?: Answers; mine?: MyRights } = {},
) {
  const answers: Answers = {
    [`GET /monitoring/lines/${LINE}`]: [
      200,
      { line_id: LINE, project_id: PROJECT, line_name: 'Sample: Travel', live_versions: ['v3'] },
    ],
    [`GET /monitoring/lines/${LINE}/test-cases`]: [
      200,
      { watch: { ...watch, ...options.watch }, items },
    ],
    'GET /catalogue/models': [200, { items: [{ id: MODEL, name: 'Judge', sample_data: true }] }],
    'POST /catalogue/check': [200, { allowed: true, reason: 'Allowed.', warnings: [] }],
    ...options.answers,
  };
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1', '').split('?');
    const [status, body] = answers[`${method} ${address}`] ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = {
    request,
    events: { subscribe: () => () => undefined },
  } as unknown as Bridge;
  render(
    <MemoryRouter>
      <RightsProvider mine={options.mine ?? null}>
        <CasesScreen params={{ id: LINE }} query={new URLSearchParams()} />
      </RightsProvider>
    </MemoryRouter>,
  );
  return {
    sent: () =>
      request.mock.calls
        .map(([call]) => call)
        .filter((it) => it.method !== 'GET' && !it.path.includes('/catalogue/'))
        .map((it) => [
          `${it.method} ${it.path.replace('/api/v1/monitoring', '')}`,
          it.body ? JSON.parse(it.body) : null,
        ]),
  };
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const textIn = (label: string | RegExp) =>
  (screen.getByLabelText(label) as HTMLTextAreaElement).value;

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

it('marks whole sentences, also over a line break', () => {
  expect(pieces('One. Two\n  three. Four.', ['Two three.'])).toEqual([
    { at: 0, text: 'One. ', isMarked: false },
    { at: 5, text: 'Two\n  three.', isMarked: true },
    { at: 17, text: ' Four.', isMarked: false },
  ]);
  expect(pieces('Costs (net) 5.', ['Costs (net) 5.'])[0]?.isMarked).toBe(true);
  expect(pieces('Nothing.', [])).toEqual([{ at: 0, text: 'Nothing.', isMarked: false }]);
});

it('shows why, both passages, and the draft with who wrote it', async () => {
  playEngine([hotel]);
  await screen.findByRole('heading', { name: 'How much is a hotel night?' });
  expect(screen.getByText('Probably wrong now')).toBeTruthy();
  expect(screen.getByText('Critical case')).toBeTruthy();
  expect(screen.getByText(/The document now says “150”/)).toBeTruthy();
  // Words say which one is new, not only the colour.
  expect(screen.getByText('A night costs at most 120 euros.').textContent).toMatch(/^Old: /);
  expect(screen.getByText('A night costs at most 150 euros.').textContent).toMatch(/^New: /);
  expect(textIn('New answer')).toBe('At most 150 euros a night.');
  expect(screen.getByText('Draft of the app')).toBeTruthy();
});

it('names the model that wrote a draft', async () => {
  const draft = {
    question: 'How much?',
    reference: '150 euros.',
    suggested_by: 'Judge',
    detail: '',
  };
  playEngine([{ ...hotel, draft }]);
  expect(await screen.findByText('Suggested by the model Judge')).toBeTruthy();
});

it('sends the text of the person, with the reason', async () => {
  const { sent } = playEngine([hotel], {
    answers: { [`POST /monitoring/test-cases/${HOTEL}/decision`]: [200, hotel] },
  });
  await screen.findByRole('heading', { name: 'How much is a hotel night?' });
  fill('New answer', 'No more than 150 euros.');
  fill(/Why\?/, 'New policy.');
  press('Use this text');
  await waitFor(() =>
    expect(sent()).toEqual([
      [
        `POST /test-cases/${HOTEL}/decision`,
        {
          decision: 'take',
          question: 'How much is a hotel night?',
          reference: 'No more than 150 euros.',
          reason: 'New policy.',
        },
      ],
    ]),
  );
});

it('takes no empty question', async () => {
  const { sent } = playEngine([hotel]);
  await screen.findByRole('heading', { name: 'How much is a hotel night?' });
  fill('New question', ' ');
  press('Use this text');
  expect(sent()).toEqual([]);
  expect(screen.getByText('Write a question and an answer first.')).toBeTruthy();
});

it('proposes to take a case out when its rule is gone, and lets a person write another', async () => {
  const { sent } = playEngine([gone], {
    answers: { [`POST /monitoring/test-cases/${gone.id}/decision`]: [200, gone] },
  });
  await screen.findByText('Nothing took its place.');
  expect(screen.queryByLabelText('New question')).toBeNull();
  press('Write another question instead');
  expect(textIn('New question')).toBe('Who gets a company phone?');
  press('Take the case out');
  await waitFor(() => expect(sent()[0]?.[1]).toMatchObject({ decision: 'remove' }));
});

it('keeps changes of the wording and new rules apart, and folded', async () => {
  playEngine([hotel, wording, rule], { watch: { to_decide: 1, only_wording: 1, new_rules: 1 } });
  await screen.findByRole('heading', { name: 'To decide (1)' });
  expect(screen.queryByText('Which class on a train?')).toBeNull();
  const folded = screen.getByText('Only the wording changed (1)').closest('details');
  if (!folded) throw new Error('It is not folded');
  folded.open = true;
  fireEvent(folded, new Event('toggle'));
  expect(await screen.findByRole('heading', { name: 'Which class on a train?' })).toBeTruthy();
  expect(screen.getByText('New rules without a test case (1)')).toBeTruthy();
});

it('says only how many blind cases are affected, and opens them with a reason', async () => {
  const { sent } = playEngine([], {
    watch: { blind_cases: 2 },
    answers: { [`POST /monitoring/lines/${LINE}/test-cases/open-blind`]: [200, { count: 2 }] },
  });
  await screen.findByText('2 blind test cases are affected');
  press('Open them');
  const dialog = within(screen.getByRole('dialog', { name: 'Open 2 blind cases' }));
  expect(dialog.getByText(/not blind any more/)).toBeTruthy();
  fireEvent.click(dialog.getByRole('button', { name: 'Open them' }));
  await dialog.findByText('Write a reason.');
  expect(sent()).toEqual([]);
  fireEvent.change(dialog.getByLabelText(/Reason/), { target: { value: 'The limit changed.' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Open them' }));
  await waitFor(() =>
    expect(sent()).toEqual([
      [`POST /lines/${LINE}/test-cases/open-blind`, { reason: 'The limit changed.' }],
    ]),
  );
});

it('leaves out what the person may not do', async () => {
  const mine: MyRights = {
    everywhere: [],
    projects: [{ project_id: PROJECT, rights: ['look', 'read_content'] }],
  };
  playEngine([hotel], { watch: { blind_cases: 1 }, mine });
  await screen.findByText('1 blind test case is affected');
  expect(screen.getByRole('heading', { name: 'How much is a hotel night?' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Open them|Use this text|Look again/ })).toBeNull();
});

it('names changed documents that it could not compare, and a failed look', async () => {
  playEngine([], {
    watch: { problem: 'The test set could not be read.', not_compared: ['Sample annex.pdf'] },
  });
  await screen.findByText('The test set could not be read.');
  expect(screen.getByText('1 changed document is not compared yet')).toBeTruthy();
  expect(screen.getByText(/Sample annex\.pdf/)).toBeTruthy();
});

it('puts decisions into the test set in one step, and lets a person take one back', async () => {
  const decided: Suggestion = {
    ...hotel,
    state: 'accepted',
    decision: 'take',
    decided_by: 'Sample expert',
    decided_at: '2026-12-03T10:00:00Z',
    new_question: 'How much is a hotel night?',
    new_reference: 'At most 150 euros a night.',
  };
  const { sent } = playEngine([decided], {
    watch: { to_apply: 1 },
    answers: {
      [`POST /monitoring/lines/${LINE}/test-cases/apply`]: [200, []],
      [`POST /monitoring/test-cases/${HOTEL}/decide-again`]: [200, hotel],
    },
  });
  await screen.findByRole('grid', { name: 'Decided, not in the test set yet' });
  press('Decide again');
  await waitFor(() => expect(sent()).toHaveLength(1));
  press('Put 1 decision into the test set');
  expect(screen.getByText(/A release then asks for a new test run/)).toBeTruthy();
  press('Make the new version');
  await waitFor(() =>
    expect(sent()[1]).toEqual([`POST /lines/${LINE}/test-cases/apply`, { reason: '' }]),
  );
});

it('asks a model only after its licence was checked', async () => {
  const { sent } = playEngine([hotel], {
    answers: { [`POST /monitoring/lines/${LINE}/test-cases/drafts`]: [202, []] },
  });
  await screen.findByRole('heading', { name: 'How much is a hotel night?' });
  press('Let a model write it');
  await screen.findByRole('option', { name: 'Judge (sample data)' });
  press('Write it');
  expect(sent()).toEqual([]);
  fill('Model', MODEL);
  await waitFor(() => expect(screen.queryByText(/it is being checked/)).toBeNull());
  press('Write it');
  await waitFor(() =>
    expect(sent()).toEqual([
      [`POST /lines/${LINE}/test-cases/drafts`, { model_id: MODEL, suggestion_ids: [HOTEL] }],
    ]),
  );
});

it('shows why a model may not be used', async () => {
  const refusal = {
    allowed: false,
    terms_name: 'Sample terms',
    reason: 'The terms forbid it.',
    next_step: 'Choose another model.',
    warnings: [],
  };
  const { sent } = playEngine([hotel], { answers: { 'POST /catalogue/check': [200, refusal] } });
  await screen.findByRole('heading', { name: 'How much is a hotel night?' });
  press('Let a model write it');
  await screen.findByRole('option', { name: 'Judge (sample data)' });
  fill('Model', MODEL);
  await screen.findByText('The terms forbid it.');
  press('Write it');
  expect(sent()).toEqual([]);
});
