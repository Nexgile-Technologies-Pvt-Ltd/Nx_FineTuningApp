import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { RightsProvider } from '../../app/rights';
import type { LogDetails } from './log';
import { RouterFrame } from './RouterFrame';
import { RouterModelScreen } from './RouterModelScreen';
import {
  type Answer,
  type Exam,
  type RouterModel,
  type RouterModels,
  type RouterModelTask,
  routerModelFacts,
} from './routerModel';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

type Reply = [status: number, body: unknown];
const ROUTES = '/api/v1/router/router-models';

/** Play the engine. The key is the method and the path below the router models. */
function playEngine(replies: Record<string, () => Reply>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    await new Promise((resolve) => setTimeout(resolve, 5));
    const [status, value] = replies[`${method} ${path.replace(ROUTES, '')}`]?.() ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

const sent = (request: ReturnType<typeof playEngine>, path: string) =>
  request.mock.calls
    .map(([call]) => call)
    .filter((call) => call.method === 'POST' && call.path === `${ROUTES}${path}`)
    .map((call) => JSON.parse(call.body || 'null'));

function open(mine: Parameters<typeof RightsProvider>[0]['mine'] = null) {
  render(
    <MemoryRouter>
      <RightsProvider mine={mine}>
        <RouterModelScreen params={{}} query={new URLSearchParams('project=p1')} />
      </RightsProvider>
    </MemoryRouter>,
  );
}

const problem = (detail: string) => ({ code: 'x', detail, next_step: 'Sample: do this.' });
const button = (name: string | RegExp) => screen.findByRole('button', { name });
const press = async (name: string | RegExp) => fireEvent.click(await button(name));
const write = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const cellsOf = (table: HTMLElement) =>
  within(table)
    .getAllByRole('row')
    .map((row) => [...row.children].map((cell) => cell.textContent));

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const usd = (amount: number) => ({ amount_micros: String(amount * 1_000_000), currency: 'USD' });
const SMALL = { target_id: 't1', name: 'Sample: Small model' };
const LARGE = { target_id: 't2', name: 'Sample: Large model' };
const NEW = { target_id: 't3', name: 'Sample: New model' };

function exam(more: Partial<Exam> = {}): Exam {
  return {
    rule_name: 'Cheapest first',
    models: [SMALL.name, LARGE.name],
    data_class: null,
    region: null,
    user_group: null,
    cases: 90,
    other_choices: 38,
    decided_percent: 86.7,
    rule: {
      right_percent: 71.1,
      answers_cost: usd(1),
      whole_cost: usd(290),
      models: [{ ...SMALL, percent: 100 }],
    },
    best: {
      right_percent: 91.1,
      answers_cost: usd(12),
      whole_cost: usd(101),
      models: [{ ...LARGE, percent: 100 }],
    },
    best_name: LARGE.name,
    router: {
      right_percent: 94.4,
      answers_cost: usd(6),
      whole_cost: usd(62),
      models: [
        { ...SMALL, percent: 57.8 },
        { ...LARGE, percent: 42.2 },
      ],
    },
    saves: usd(228),
    saves_at_least: usd(140),
    saves_at_most: usd(316),
    result: 'better',
    ...more,
  };
}
function model(more: Partial<RouterModel> = {}): RouterModel {
  return {
    id: 'm1',
    task: 'Claims triage',
    state: 'done',
    job_id: 'j1',
    started_at: '2026-12-25T09:00:00Z',
    started_by: 'Local user',
    finished_at: '2026-12-25T09:00:20Z',
    test_set_version: 3,
    wrong: usd(1),
    cases: 270,
    exam_cases: 90,
    models: [
      { ...SMALL, right_percent: 70 },
      { ...LARGE, right_percent: 92 },
    ],
    exams: [exam()],
    is_on: false,
    turned_on_at: null,
    turned_on_by: null,
    works_with: ['Cheapest first'],
    moves_in_steps: false,
    use: null,
    problem: null,
    next_step: null,
    ...more,
  };
}
const use = (more: Partial<NonNullable<RouterModel['use']>> = {}) => ({
  requests: 400,
  decided_percent: 82,
  familiar_percent: 95.5,
  wanted: [
    { ...SMALL, percent: 60 },
    { ...LARGE, percent: 40 },
  ],
  changes: [],
  ...more,
});
const on = (more: Partial<RouterModel> = {}) =>
  model({
    is_on: true,
    turned_on_at: '2026-12-25T10:00:00Z',
    turned_on_by: 'Local user',
    use: use(),
    ...more,
  });
function task(more: Partial<RouterModelTask> = {}): RouterModelTask {
  return {
    task: 'Claims triage',
    models: [
      { ...SMALL, problem: null },
      { ...LARGE, problem: null },
    ],
    test_set_name: 'Sample: Claims',
    test_set_version: 3,
    cases: 270,
    different: 84,
    missing: [],
    currency: 'USD',
    newest: null,
    active: null,
    ...more,
  };
}
const found = (...tasks: RouterModelTask[]): RouterModels => ({
  least_cases: 200,
  least_different: 30,
  least_models: 2,
  tasks,
});

const TRAIN = 'Train a router model for Claims triage';
const TURN_ON = 'Turn on the router model for Claims triage';
const TURN_OFF = 'Turn off the router model for Claims triage';

/** The words that a blocked button gives as its reason. */
async function reasonOf(name: string): Promise<string | null> {
  const blocked = await button(name);
  expect(blocked.getAttribute('aria-disabled')).toBe('true');
  const id = blocked.getAttribute('aria-describedby') ?? '';
  return document.getElementById(id)?.textContent ?? null;
}

it('says how much is missing, and offers no training', async () => {
  const request = playEngine({
    'GET ': () => [
      200,
      found(
        task({
          cases: 120,
          different: 12,
          missing: ['Sample: 80 test cases are missing.', 'Sample: 18 cases are too few.'],
          models: [
            { ...SMALL, problem: null },
            { ...NEW, problem: 'It has no finished run with this version of the test set.' },
          ],
        }),
      ),
    ],
  });
  open();
  expect(await screen.findByText('Not trained yet')).toBeTruthy();
  expect(screen.getByText('Sample: 80 test cases are missing.')).toBeTruthy();
  expect(screen.getByText('Sample: 18 cases are too few.')).toBeTruthy();
  expect(screen.getByText(/needs 200 cases, 30 of them with a difference, and 2/)).toBeTruthy();
  const waiting = screen.getByRole('grid', { name: /do not take part/ });
  expect(cellsOf(waiting)[1]).toEqual([
    NEW.name,
    'It has no finished run with this version of the test set.',
  ]);
  expect(await reasonOf(TRAIN)).toMatch(/Too few test results/);
  await press(TRAIN);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(sent(request, '')).toEqual([]);
});

it('explains itself without a task, and shows a problem of the engine', async () => {
  let fails = true;
  playEngine({
    'GET ': () => (fails ? [500, problem('Sample: the engine failed')] : [200, found()]),
  });
  open();
  expect(screen.getByText('Loading the router models')).toBeTruthy();
  const again = await button(/try again/i);
  expect(screen.getByText('Sample: the engine failed')).toBeTruthy();
  fails = false;
  fireEvent.click(again);
  expect(await screen.findByText('The policy has no tasks yet')).toBeTruthy();
});

it('asks what a wrong answer costs, trains, and shows the result by itself', async () => {
  let newest: RouterModel | null = null;
  const request = playEngine({
    'GET ': () => [200, found(task({ newest }))],
    'POST ': () => {
      newest = model({ state: 'running', finished_at: null, exams: [], works_with: [] });
      return [202, newest];
    },
  });
  open();
  await press(TRAIN);
  const dialog = await screen.findByRole('dialog', { name: /Train a router model for “Claims/ });
  expect(within(dialog).getByText(/asks no model, so it costs nothing/)).toBeTruthy();
  const start = within(dialog).getByRole('button', { name: 'Start the training' });
  write('What one wrong answer costs you', '0');
  fireEvent.click(start);
  expect(await screen.findByText('Enter an amount above zero.')).toBeTruthy();
  expect(sent(request, '')).toEqual([]);
  write('What one wrong answer costs you', '2.5');
  fireEvent.click(start);
  expect(await screen.findByText('In training')).toBeTruthy();
  expect(sent(request, '')).toEqual([
    { task: 'Claims triage', wrong: { amount_micros: '2500000', currency: 'USD' } },
  ]);
  expect(await reasonOf(TRAIN)).toMatch(/runs already/);
  newest = model();
  expect(
    await screen.findByText('The router model is better', {}, { timeout: 10_000 }),
  ).toBeTruthy();
}, 20_000);

it('compares the rule, the best model and the router model, and turns it on', async () => {
  let refuses = true;
  let newest = model();
  const request = playEngine({
    'GET ': () => [200, found(task({ newest, active: newest.is_on ? newest : null }))],
    'POST /m1/on': () => {
      if (refuses) {
        return [409, problem('Sample: it does not beat the rules any more')];
      }
      newest = on();
      return [200, newest];
    },
  });
  open();
  const table = await screen.findByRole('grid', { name: /The rule “Cheapest first” and the/ });
  expect(cellsOf(table)).toEqual([
    ['Who chooses', 'Good answers', 'Price of 1,000', 'With mistakes', 'Who answers'],
    ['The rule “Cheapest first”', '71.1%', '$1.00', '$290.00', '100% Sample: Small model'],
    [
      'Always “Sample: Large model”, the best model',
      '91.1%',
      '$12.00',
      '$101.00',
      '100% Sample: Large model',
    ],
    [
      'The router model',
      '94.4%',
      '$6.00',
      '$62.00',
      '57.8% Sample: Small model42.2% Sample: Large model',
    ],
  ]);
  expect(
    screen.getByText(
      /it saves \$228\.00 against this rule, with 95% certainty between \$140\.00 and \$316\.00\. Against always taking “Sample: Large model”, it saves \$39\.00\./,
    ),
  ).toBeTruthy();
  expect(screen.getByText(/180 cases to learn from, and 90 others for the exam/)).toBeTruthy();
  expect(screen.getByText(/In 86\.7% of the cases enough of them agreed/)).toBeTruthy();
  expect(screen.getByText('Off. The rules decide')).toBeTruthy();

  await press(TURN_ON);
  const dialog = await screen.findByRole('alertdialog');
  expect(within(dialog).getByText(/this rule decided until now: “Cheapest first”/)).toBeTruthy();
  const confirm = within(dialog).getByRole('button', { name: 'Turn it on' });
  fireEvent.click(confirm);
  expect(await within(dialog).findByText(/does not beat the rules any more/)).toBeTruthy();
  refuses = false;
  fireEvent.click(within(dialog).getByRole('button', { name: 'Turn it on' }));
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  expect(await button(TURN_OFF)).toBeTruthy();
  expect(screen.queryByRole('button', { name: TURN_ON })).toBeNull();
  expect(sent(request, '/m1/on')).toHaveLength(2);
});

it.each([
  [{ result: 'not_certain', saves_at_least: usd(-3), saves_at_most: usd(5) }, /-\$3\.00 and \$5/],
  [{ result: 'same_choices', other_choices: 4 }, /another model in only 4 of 90 cases/],
  [{ result: 'best_model_is_as_good' }, /requests to “Sample: Large model”. That is simpler/],
] satisfies [Partial<Exam>, RegExp][])('does not go on without a win: %o', async (more, why) => {
  const newest = model({ exams: [exam(more)], works_with: [] });
  const request = playEngine({ 'GET ': () => [200, found(task({ newest }))] });
  open();
  expect(await screen.findByText(why)).toBeTruthy();
  expect(await reasonOf(TURN_ON)).toBe(
    'It is not better than the rules on cases that it has not seen.',
  );
  await press(TURN_ON);
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(sent(request, '/m1/on')).toEqual([]);
});

it('leads to the decision when a person has to say yes first', async () => {
  let decided = false;
  let newest = model();
  playEngine({
    'GET ': () => [200, found(task({ newest, active: newest.is_on ? newest : null }))],
    'POST /m1/on': () => {
      if (!decided) return [409, { ...problem('Sample: Ask first.'), code: 'registry.gate_open' }];
      newest = on();
      return [200, newest];
    },
  });
  open();
  const turnOn = async () => {
    await press(TURN_ON);
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn it on' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
  };
  await turnOn();
  await screen.findByText(/Sample: Ask first\. When the answer is yes, do this step again/);
  const link = screen.getByRole('link', { name: 'Open “Decisions”' });
  expect(link.getAttribute('href')).toBe('/registry/gates');
  expect(screen.getByText('Off. The rules decide')).toBeTruthy();
  decided = true;
  await turnOn();
  expect(await button(TURN_OFF)).toBeTruthy();
  expect(screen.queryByText(/Sample: Ask first/)).toBeNull();
});

it('suggests a new check when the questions change, and knows no new model', async () => {
  const active = on({
    use: use({
      changes: [
        { kind: 'unknown_questions', name: null, now_percent: 31, exam_percent: 4 },
        { kind: 'other_models', name: LARGE.name, now_percent: 75, exam_percent: 42.2 },
      ],
    }),
  });
  const models = [SMALL, LARGE, NEW].map((one) => ({ ...one, problem: null }));
  let current: RouterModel | null = active;
  const request = playEngine({
    'GET ': () => [200, found(task({ models, newest: current ?? model(), active: current }))],
    'POST /m1/off': () => {
      current = null;
      return [200, model()];
    },
  });
  open();
  expect(await screen.findByText('On')).toBeTruthy();
  expect(
    screen.getByText('The questions have changed. Check this router model again.'),
  ).toBeTruthy();
  expect(
    screen.getByText('31% of the questions are unlike the test cases. In the exam it was 4%.'),
  ).toBeTruthy();
  expect(screen.getByText(/wants “Sample: Large model” for 75% of the questions/)).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Open the test sets' }).getAttribute('href')).toBe(
    '/evaluation',
  );
  expect(screen.getByText('It does not know “Sample: New model”.')).toBeTruthy();
  expect(screen.getByText(/^400\. It was sure enough to decide 82% of them/)).toBeTruthy();
  await press(TURN_OFF);
  await press('Turn it off');
  expect(await screen.findByText('Off. The rules decide')).toBeTruthy();
  expect(sent(request, '/m1/off')).toHaveLength(1);
});

it('rests while the task moves in steps, and says so', async () => {
  const active = on({ moves_in_steps: true });
  playEngine({ 'GET ': () => [200, found(task({ newest: active, active }))] });
  open();
  expect(await screen.findByText('On, but it rests')).toBeTruthy();
  expect(screen.getByText(/rests while this task moves to another model in steps/)).toBeTruthy();
  const link = screen.getByRole('link', { name: 'Open the moves' });
  expect(link.getAttribute('href')).toBe('/router/moves');
});

it('says why a router model that is on rests, and shows a failed new training beside it', async () => {
  const active = on({ id: 'm0', exams: [], works_with: [], use: use({ requests: 0, wanted: [] }) });
  const newest = model({
    state: 'failed',
    exams: [],
    works_with: [],
    problem: 'Sample: the questions are too short.',
    next_step: 'Sample: add whole questions.',
  });
  playEngine({ 'GET ': () => [200, found(task({ newest, active }))] });
  open();
  expect(await screen.findByText('On, but it rests')).toBeTruthy();
  expect(screen.getByText('No rule lets it choose now.')).toBeTruthy();
  expect(screen.getByRole('heading', { name: 'The newest training' })).toBeTruthy();
  expect(screen.getByText('Sample: the questions are too short.')).toBeTruthy();
  expect(screen.getByText('Sample: add whole questions.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: TURN_ON })).toBeNull();
  expect(screen.queryByLabelText('Try a question')).toBeNull();
});

it.each([
  [
    {},
    'The rule would take “Sample: Small model”, but 100% of the votes in the router model are against it.',
  ],
  [{ target_name: SMALL.name }, 'The rule would take the same model.'],
  [
    { target_name: SMALL.name, decided: false, confidence: 0.6 },
    'Only 60% of the votes in the router model are for another one, so the rule decides.',
  ],
  [
    { target_name: SMALL.name, decided: false, is_familiar: false },
    'The question is unlike the test cases, so the rule decides.',
  ],
] satisfies [Partial<Answer>, string][])('shows who would answer: %o', async (more, why) => {
  const answer: Answer = {
    target_name: LARGE.name,
    rule_target_name: SMALL.name,
    decided: true,
    is_familiar: true,
    confidence: 1,
    guesses: [
      { ...SMALL, good_percent: 21, answers_cost: usd(1), whole_cost: usd(791) },
      { ...LARGE, good_percent: 90, answers_cost: usd(12), whole_cost: usd(112) },
    ],
    ...more,
  };
  const request = playEngine({
    'GET ': () => [200, found(task({ newest: model() }))],
    'POST /m1/questions': () => [200, answer],
  });
  open();
  await screen.findByLabelText('Try a question');
  await press('Show who would answer');
  expect(await screen.findByText('Write a question.')).toBeTruthy();
  write('Try a question', 'Sample: is a broken window at sea covered?');
  await press('Show who would answer');
  expect(await screen.findByText(`“${answer.target_name}” would answer it.`)).toBeTruthy();
  expect(screen.getByText(why)).toBeTruthy();
  const table = screen.getByRole('grid', { name: 'What it expects of each model' });
  expect(cellsOf(table).slice(1)).toEqual([
    [SMALL.name, '21%', '$1.00', '$791.00'],
    [LARGE.name, '90%', '$12.00', '$112.00'],
  ]);
  expect(sent(request, '/m1/questions')).toEqual([
    { question: 'Sample: is a broken window at sea covered?' },
  ]);
});

it('offers only what this person may do', async () => {
  playEngine({ 'GET ': () => [200, found(task({ newest: model() }))] });
  open({ everywhere: ['look'], projects: [] });
  expect(await screen.findByText('The router model is better')).toBeTruthy();
  for (const name of [TRAIN, TURN_ON, TURN_OFF]) {
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
});

it('says in the log what the router model did', () => {
  const said: NonNullable<LogDetails['router_model']> = {
    id: 'm1',
    target_name: LARGE.name,
    confidence: 0.9,
    is_familiar: true,
    decided: true,
    chances: [
      { target_id: 't1', target_name: SMALL.name, percent: 21 },
      { target_id: 't2', target_name: LARGE.name, percent: 90 },
    ],
  };
  const facts = (more: Partial<typeof said>) =>
    routerModelFacts({ router_model: { ...said, ...more } } as LogDetails).map((f) => f.value);
  expect(facts({})).toEqual([
    'It chose “Sample: Large model”, with 90% of its votes',
    'Sample: Small model 21%, Sample: Large model 90%',
  ]);
  expect(facts({ decided: false, confidence: 0.6 })[0]).toMatch(
    /with only 60% of its votes, so the rule/,
  );
  expect(facts({ decided: false, is_familiar: false })[0]).toMatch(/unlike its test cases/);
  expect(routerModelFacts({ router_model: null } as LogDetails)).toEqual([]);
});

it('keeps the focus on the tabs while a person goes along them with the keyboard', async () => {
  const part = (active: '/router/shadow' | '/router/router-model' | '/router/prices') => (
    <Route
      key={active}
      path={active}
      element={
        <RouterFrame key={active} active={active} projectId="p1">
          <p>Sample part</p>
        </RouterFrame>
      }
    />
  );
  render(
    <MemoryRouter initialEntries={['/router/shadow']}>
      <Routes>
        {part('/router/shadow')}
        {part('/router/router-model')}
        {part('/router/prices')}
      </Routes>
    </MemoryRouter>,
  );
  const focused = () => document.activeElement?.textContent;
  // The app does not put the focus on a tab when somebody opens the screen in another way.
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(focused()).not.toBe('Shadow');
  screen.getByRole('tab', { name: 'Shadow' }).focus();
  for (const next of ['Router model', 'Prices']) {
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'ArrowRight' });
    await waitFor(() => {
      expect(screen.getByRole('tab', { selected: true }).textContent).toBe(next);
      expect(focused()).toBe(next);
    });
  }
});
