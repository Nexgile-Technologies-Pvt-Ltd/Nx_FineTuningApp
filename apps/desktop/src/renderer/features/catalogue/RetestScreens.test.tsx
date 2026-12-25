import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, expect, it } from 'vitest';
import { type Answers, playEngine } from './playEngine';
import { RetestLineScreen } from './RetestLineScreen';
import { RetestsNotice } from './RetestsNotice';
import { RetestsScreen } from './RetestsScreen';

// Every model, name, score and price in this file is made up.
const usd = (micros: string) => ({ amount_micros: micros, currency: 'USD' });

const numbers = {
  run_id: 'run-1',
  cases: 200,
  passed: 176,
  errors: 0,
  rate: 0.88,
  low: 0.83,
  high: 0.92,
  passes: true,
  why: '',
  saw_blind: false,
  difference: 'no_clear_difference',
  change: 0.005,
  change_low: null,
  change_high: null,
  cost_per_1000: usd('40000'),
  p95_ms: 900,
};
const model = {
  model_id: 'sample-new',
  model_name: 'Sample New 4B',
  step: 'done',
  not_tested: null,
  not_tuned: null,
  tokens: null,
  training: null,
  untuned: numbers,
  tuned: null,
  live_cost: usd('90000'),
  version_id: null,
  version_name: null,
};
const cost = {
  low: usd('1000000'),
  high: usd('2000000'),
  is_complete: true,
  notes: ['The tests run on this computer, and no judge has to be paid.'],
  download_bytes: 2_000_000_000,
  low_seconds: 1800,
  high_seconds: 3600,
};
const ended = {
  id: 'test-1',
  project_id: 'project-1',
  line_id: 'line-1',
  trigger: 'person',
  started_by: 'Sample Person',
  state: 'succeeded',
  says: '',
  tune: false,
  live_version_id: 'version-1',
  live_version_name: 'v1',
  live_model_name: 'Sample Base 3B',
  test_set_id: 'set-1',
  test_set_name: 'Sample cases',
  test_set_version: 2,
  models: [model],
  cost,
  outcome: 'stop_tuning',
  best_model_id: 'sample-new',
  headline: 'Sample New 4B is good enough without tuning.',
  detail: 'It passed 176 of 200 cases and every rule of this model line.',
  next_step: 'Look at the fit check.',
  fit_verdict_id: null,
  created_at: '2026-12-25T10:00:00Z',
  ended_at: '2026-12-25T11:00:00Z',
};
const running = {
  ...ended,
  id: 'test-2',
  state: 'running',
  says: 'A candidate is trained on Sample New 4B.',
  outcome: null,
  headline: '',
  ended_at: null,
  models: [{ ...model, untuned: null, step: 'untuned' }],
};
const offer = {
  model_id: 'sample-new',
  name: 'Sample New 4B',
  publisher: 'Sample Publisher',
  parameters: 4_000_000_000,
  runs_here: 'yes',
  reason: '',
  is_here: false,
  was_tested: false,
};
const page = {
  line_id: 'line-1',
  line_name: 'Sample line',
  project_id: 'project-1',
  project_name: 'Sample project',
  problem: null,
  next_step: null,
  live_version_name: 'v1',
  live_model_name: 'Sample Base 3B',
  test_set_name: 'Sample cases',
  test_set_version: 2,
  cases: 300,
  offers: [offer],
  left_out: 2,
  tests: [] as unknown[],
  schedule: {
    every: null,
    starts_alone: false,
    tune: false,
    most_cost: null,
    next_at: null,
    note: '',
  },
};
const row = {
  line_id: 'line-1',
  line_name: 'Sample line',
  project_id: 'project-1',
  project_name: 'Sample project',
  live_version_name: 'v1',
  live_model_name: 'Sample Base 3B',
  newest: null as unknown,
  every: 'quarter',
  next_at: '2027-03-25T10:00:00Z',
};
const LINE = 'GET /retests/lines/line-1';

afterEach(cleanup);

function showLine(answers: Answers, of: object = {}) {
  playEngine({ [LINE]: () => [200, { ...page, ...of }], ...answers });
  render(
    <MemoryRouter initialEntries={['/catalogue/retests/line-1']}>
      <Routes>
        <Route path="/catalogue/retests/:lineId" element={<RetestLineScreen />} />
      </Routes>
    </MemoryRouter>,
  );
}

function showList(answer: object, element = <RetestsScreen />) {
  playEngine({ 'GET /retests/lines': () => [200, answer] });
  render(<MemoryRouter>{element}</MemoryRouter>);
}

async function chooseNewModel() {
  const row = await screen.findByRole('row', { name: /Sample New 4B/ });
  fireEvent.click(within(row).getByRole('checkbox'));
}

it('lists the live model lines with their last test and their schedule', async () => {
  showList({ items: [{ ...row, newest: ended }], without_live: 3, missing: [] });
  const link = await screen.findByRole('link', { name: 'Sample line' });
  expect(link.getAttribute('href')).toBe('/catalogue/retests/line-1');
  screen.getByText('Tuning is not needed any more');
  screen.getByText('Every three months');
  screen.getByText(/3 model lines have no live version/);
});

it('says which parts of the app are missing', async () => {
  showList({ items: [], without_live: 0, missing: ['evaluation', 'training'] });
  await screen.findByText('This version of the app cannot test new base models yet');
  screen.getByText('It needs these parts: Evaluation, Training.');
});

it('says what to do when no line has a live version', async () => {
  showList({ items: [], without_live: 2, missing: [] });
  await screen.findByText('No model line has a live version yet');
});

it('shows the estimate before a test starts, and sends the cost that was seen', async () => {
  const sent: unknown[] = [];
  const plan = { models: [{ ...model, untuned: null, step: 'loading' }], cost };
  showLine({
    'POST /retests/lines/line-1/plan': (body) => {
      sent.push(JSON.parse(body ?? '{}'));
      return [200, plan];
    },
    'POST /retests/lines/line-1/tests': (body) => {
      sent.push(JSON.parse(body ?? '{}'));
      return [201, running];
    },
  });
  await screen.findByText(/2 models are not offered/);
  fireEvent.click(screen.getByRole('button', { name: 'Estimate the cost' }));
  expect(sent).toHaveLength(0);
  screen.getByText('No model is chosen. Choose at least one.');
  expect(screen.queryByRole('button', { name: 'Start the test' })).toBeNull();
  await chooseNewModel();
  fireEvent.click(screen.getByLabelText(/^Also tune a candidate/));
  fireEvent.click(screen.getByRole('button', { name: 'Estimate the cost' }));
  const before = within(await screen.findByRole('region', { name: 'Estimate' }));
  before.getByText('Between $1.00 and $2.00');
  before.getByText('Between 30 min and 1 h');
  before.getByText(/no judge has to be paid/);
  fireEvent.click(screen.getByRole('button', { name: 'Start the test' }));
  await waitFor(() =>
    expect(sent).toEqual([
      { model_ids: ['sample-new'], tune: true },
      { model_ids: ['sample-new'], tune: true, seen_cost: usd('2000000') },
    ]),
  );
});

it('drops the estimate when the choice changes', async () => {
  const plan = { models: [{ ...model, untuned: null }], cost };
  showLine({ 'POST /retests/lines/line-1/plan': () => [200, plan] });
  await chooseNewModel();
  fireEvent.click(screen.getByRole('button', { name: 'Estimate the cost' }));
  await screen.findByRole('region', { name: 'Estimate' });
  fireEvent.click(screen.getByLabelText(/^Also tune a candidate/));
  expect(screen.queryByRole('region', { name: 'Estimate' })).toBeNull();
});

it('names what cannot be tested, and starts nothing when nothing is left', async () => {
  const no = { ...model, untuned: null, not_tested: 'It needs 40 GB, and there are 8 GB.' };
  showLine({ 'POST /retests/lines/line-1/plan': () => [200, { models: [no], cost }] });
  await chooseNewModel();
  fireEvent.click(screen.getByRole('button', { name: 'Estimate the cost' }));
  await screen.findByText(/, not tested: It needs 40 GB/);
  screen.getByText('This test cannot be done now');
  screen.getByText('None of these models can be tested now.');
  expect(screen.queryByText('Cost')).toBeNull();
});

it('does not guess a cost that nobody knows', async () => {
  const unknown = { ...cost, low: null, high: null, is_complete: false, high_seconds: null };
  showLine({ 'POST /retests/lines/line-1/plan': () => [200, { models: [model], cost: unknown }] });
  await chooseNewModel();
  fireEvent.click(screen.getByRole('button', { name: 'Estimate the cost' }));
  await screen.findByRole('region', { name: 'Estimate' });
  expect(screen.getAllByText('Nobody knows it yet')).toHaveLength(2);
});

it('shows the result with its numbers, and the way to the fit check', async () => {
  showLine({}, { tests: [ended] });
  const card = within(await screen.findByRole('region', { name: 'Result of the last test' }));
  card.getByText('Sample New 4B is good enough without tuning.');
  expect(card.getByRole('link', { name: '176 of 200 cases passed' }).getAttribute('href')).toBe(
    '/evaluation/runs/run-1',
  );
  card.getByText('No clear difference to the live version (+0.5 points)');
  card.getByText('It meets the release rules.');
  card.getByText('$0.04');
  card.getByText('Live version: $0.09');
  expect(card.getByRole('link', { name: 'Open the fit check' }).getAttribute('href')).toBe(
    '/fit?project=project-1&line=line-1',
  );
});

it('leads from “retune” to the candidate and its gate', async () => {
  const tuned = { ...model, tuned: { ...numbers, difference: 'better' }, version_id: 'version-2' };
  const test = {
    ...ended,
    tune: true,
    outcome: 'retune',
    models: [{ ...tuned, version_name: 'v2' }],
  };
  showLine({}, { tests: [test, { ...ended, id: 'test-0', headline: 'Keep v1.' }] });
  const link = await screen.findByRole('link', { name: 'Open v2' });
  expect(link.getAttribute('href')).toBe('/registry/versions/version-2');
  screen.getByText('Better than the live version (+0.5 points)');
  within(screen.getByRole('region', { name: 'Earlier tests' })).getByText('Keep v1.');
});

it('stops a test after a question', async () => {
  let stopped = 0;
  showLine(
    {
      'POST /retests/tests/test-2/cancel': () => {
        stopped += 1;
        return [200, { ...running, state: 'cancelled' }];
      },
    },
    { tests: [running] },
  );
  await screen.findByText('A candidate is trained on Sample New 4B.');
  expect(screen.queryByRole('region', { name: 'Test new base models' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Stop the test' }));
  const dialog = within(await screen.findByRole('alertdialog', { hidden: true }));
  expect(stopped).toBe(0);
  fireEvent.click(dialog.getByRole('button', { name: 'Stop the test', hidden: true }));
  await waitFor(() => expect(stopped).toBe(1));
});

it('asks before a scheduled test costs anything', async () => {
  const sent: unknown[] = [];
  const asks = { ...running, state: 'asks', says: '', trigger: 'schedule' };
  showLine(
    {
      'POST /retests/tests/test-2/start': (body) => {
        sent.push(JSON.parse(body ?? '{}'));
        return [200, running];
      },
    },
    { tests: [asks] },
  );
  const card = within(await screen.findByRole('region', { name: 'New models were found' }));
  card.getByText('Between $1.00 and $2.00');
  fireEvent.click(card.getByRole('button', { name: 'Start this test' }));
  await waitFor(() => expect(sent).toEqual([{ seen_cost: usd('2000000') }]));
});

it('saves a schedule with a limit for the cost', async () => {
  const sent: unknown[] = [];
  showLine({
    'PUT /retests/lines/line-1/schedule': (body) => {
      sent.push(JSON.parse(body ?? '{}'));
      return [200, page.schedule];
    },
  });
  fireEvent.change(await screen.findByLabelText('How often'), { target: { value: 'quarter' } });
  fireEvent.click(screen.getByLabelText(/^Start without asking/));
  fireEvent.click(screen.getByRole('button', { name: 'Save the schedule' }));
  screen.getByText('The limit is missing. Enter the most a test may cost.');
  expect(sent).toHaveLength(0);
  fireEvent.change(screen.getByLabelText('The most that one test may cost'), {
    target: { value: '12.50' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save the schedule' }));
  await waitFor(() =>
    expect(sent).toEqual([
      { every: 'quarter', starts_alone: true, tune: false, most_cost: usd('12500000') },
    ]),
  );
});

it('says why a line cannot be tested', async () => {
  showLine({}, { problem: 'This model line has no test set.', next_step: 'Make a test set.' });
  await screen.findByText('This model line has no test set.');
  expect(screen.queryByRole('region', { name: 'Test new base models' })).toBeNull();
});

it('tells on the list of models that new ones wait for a yes', async () => {
  const asks = { ...running, state: 'asks' };
  showList({ items: [{ ...row, newest: asks }], without_live: 0, missing: [] }, <RetestsNotice />);
  await screen.findByText(/There are new base models for “Sample line”/);
});
