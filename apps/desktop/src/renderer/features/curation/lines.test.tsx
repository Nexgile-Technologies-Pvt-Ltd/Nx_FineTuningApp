import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { CurationScreen } from './CurationScreen';
import { API, AT, ID, PROJECT, playEngine, sayJobChanged, show } from './testing';

const LINES = `${API}/map/lines`;
const LINE = '01900000-0000-7000-8000-000000000061';
const TERM = '01900000-0000-7000-8000-000000000062';
const TEST_SET = '01900000-0000-7000-8000-000000000063';
const RUN = '01900000-0000-7000-8000-000000000064';
const ONE = `${LINES}/${LINE}`;
const tab = new URLSearchParams({ project: PROJECT, tab: 'coverage' });

const line = {
  line_id: LINE,
  line_name: 'SAMPLE Claims',
  project_id: PROJECT,
  uses_map: false,
  reason: 'The map is off. Nobody has compared yet whether it helps this model line.',
  changed_by: null,
  changed_at: null,
  settings: { fewest_pairs: 5, fewest_cases: 2, model_id: 'qwen' },
  dataset: { id: ID, name: 'SAMPLE pairs', number: 3 },
  chosen_dataset_id: null,
  datasets: [{ id: ID, name: 'SAMPLE pairs', number: 3 }],
  pairs: 700,
  cases: 40,
  blind_cases: 10,
  counted_at: AT,
  compared_at: AT,
  is_old: false,
  terms: 12,
  thin_terms: 3,
  conflicts: 1,
  run: null,
};
const excess = {
  term_id: TERM,
  name: 'excess',
  definition: 'The part that a customer pays',
  pairs: 1,
  cases: 0,
  chunks: 4,
  conflicts: 1,
  not_needed: false,
  gaps: ['pairs', 'cases'],
  chunk_ids: [ID],
};
const enough = {
  ...excess,
  term_id: ID,
  name: 'claim',
  pairs: 80,
  cases: 9,
  gaps: [],
  conflicts: 0,
};
const conflict = {
  id: RUN,
  term_id: TERM,
  term: 'excess',
  dataset_version_id: ID,
  first: { row_id: '1', question: 'How high is it?', answer: '150 euros.', documents: ['A.pdf'] },
  second: {
    row_id: '2',
    question: 'What does a customer pay?',
    answer: '300 euros.',
    documents: [],
  },
};
const plan = {
  run_id: RUN,
  run_name: 'SAMPLE run',
  dataset: line.dataset,
  test_set_id: TEST_SET,
  test_set_name: 'SAMPLE test',
  test_cases: 40,
  thin_terms: 2,
  problem: null,
  next_step: null,
};
const nothing = { passed: null, cases: null, rate: null, low: null, high: null };
const side = {
  side: 'with_map',
  passage_count: 50,
  dataset_version_id: ID,
  run_id: RUN,
  version_id: null,
  version_name: null,
  test_id: null,
  ...nothing,
};
const trial = {
  id: '01900000-0000-7000-8000-000000000065',
  state: 'running',
  step: 'training',
  steps: ['passages', 'pairs', 'datasets', 'training', 'tests'],
  reason: 'Both models are trained.',
  next_step: null,
  screen_path: null,
  warnings: [],
  sides: [side, { ...side, side: 'without_map' }],
  verdict: null,
  differences: [],
  decision: null,
  decided_by: null,
  decided_at: null,
  started_by: 'Sample Person',
  started_at: AT,
  ended_at: null,
};
const difference = {
  name: null,
  difference: 'better',
  cases: 200,
  fixed: 34,
  broken: 4,
  change: 0.15,
  low: 0.09,
  high: 0.21,
  detail: '',
};
const mixed = {
  ...trial,
  state: 'done',
  step: 'tests',
  reason: null,
  verdict: 'mixed',
  warnings: ['The test set was made with the help of the same map.'],
  sides: [
    { ...side, passed: 180, cases: 200, rate: 0.9, low: 0.85, high: 0.94 },
    { ...side, side: 'without_map', passed: 150, cases: 200, rate: 0.75, low: 0.68, high: 0.81 },
  ],
  differences: [
    difference,
    {
      ...difference,
      name: 'Travel',
      difference: 'worse',
      cases: 20,
      change: -0.4,
      low: null,
      high: null,
    },
  ],
};
const answers = {
  [`GET ${LINES}`]: [line],
  [`GET ${API}/classification/models`]: [
    { id: 'qwen', name: 'SAMPLE small model', allowed: true, reason: '', next_step: null },
  ],
  [`GET ${ONE}/terms`]: { items: [excess, enough], next_cursor: null },
  [`GET ${ONE}/conflicts`]: { items: [conflict], next_cursor: null },
  [`GET ${ONE}/trial-plan`]: plan,
  [`GET ${ONE}/trials`]: [],
};

function open(more: Record<string, unknown> = {}) {
  const sent = playEngine({ ...answers, ...more });
  show(<CurationScreen params={{}} query={tab} />);
  return sent;
}

const card = async (title: string) => {
  const heading = await screen.findByRole('heading', { name: title });
  return within(heading.closest('section') as HTMLElement);
};

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

describe('the map for a model line', () => {
  it('shows the numbers, and says that no number counts the blind cases', async () => {
    open();
    const numbers = await card('SAMPLE Claims');
    expect(numbers.getByText('3 of 12')).toBeTruthy();
    expect(numbers.getByText('40, and 10 blind cases that no number here counts')).toBeTruthy();
    const terms = await card('Terms');
    const row = (await terms.findByText('excess')).closest('[role=row]') as HTMLElement;
    expect(within(row).getByText('Few pairs, Few test cases')).toBeTruthy();
    expect(terms.getByText('Enough')).toBeTruthy();
  });

  it('counts, and compares the answers only with a model', async () => {
    const run = {
      id: RUN,
      project_id: PROJECT,
      kind: 'map_lines',
      state: 'running',
      done: 1,
      total: 9,
      result: {},
      error: null,
      error_next_step: null,
      created_at: AT,
      finished_at: null,
    };
    let state = 'running';
    const sent = open({
      [`PUT ${ONE}/settings`]: null,
      [`POST ${ONE}/counts`]: run,
      [`GET ${API}/runs/${RUN}`]: () => ({ ...run, state }),
    });
    const numbers = await card('SAMPLE Claims');
    fireEvent.change(numbers.getByLabelText(/Pairs that a term/), { target: { value: '0' } });
    expect(numbers.getByText('Enter 1 to 1,000.')).toBeTruthy();
    fireEvent.change(numbers.getByLabelText(/Pairs that a term/), { target: { value: '8' } });
    fireEvent.click(numbers.getByLabelText(/contradict each other/));
    fireEvent.click(numbers.getByRole('button', { name: 'Count again' }));
    await numbers.findByText('Counting');
    expect(sent.find((it) => it.call === `PUT ${ONE}/settings`)?.body).toEqual({
      fewest_pairs: 8,
      fewest_cases: 2,
      model_id: 'qwen',
    });
    expect(sent.find((it) => it.call === `POST ${ONE}/counts`)?.body).toEqual({
      dataset_version_id: null,
      compare_answers: true,
    });
    const before = sent.filter((it) => it.call === `GET ${ONE}/terms`).length;
    state = 'succeeded';
    sayJobChanged(RUN);
    await waitFor(() =>
      expect(sent.filter((it) => it.call === `GET ${ONE}/terms`).length).toBeGreaterThan(before),
    );
  });

  it('marks a term as not needed, and adds a test case for it', async () => {
    const sent = open({
      [`PUT ${ONE}/terms/${TERM}`]: null,
      [`POST ${ONE}/cases`]: null,
      'GET /api/v1/evaluation/test-sets': {
        items: [{ test_set: { id: TEST_SET, name: 'SAMPLE test', kind: 'quality' } }],
        next_cursor: null,
      },
    });
    const terms = await card('Terms');
    fireEvent.click(await terms.findByText('excess'));
    const panel = within(await screen.findByRole('dialog'));
    expect(panel.getByText('The part that a customer pays')).toBeTruthy();
    fireEvent.click(await panel.findByRole('button', { name: 'Add the test case' }));
    expect(await panel.findByText('Type the right answer.')).toBeTruthy();
    fireEvent.change(panel.getByLabelText(/Question/), { target: { value: 'What is it?' } });
    fireEvent.change(panel.getByLabelText(/Right answer/), { target: { value: '150 euros' } });
    fireEvent.click(panel.getByRole('button', { name: 'Add the test case' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call === `POST ${ONE}/cases`)?.body).toEqual({
        term_id: TERM,
        test_set_id: TEST_SET,
        question: 'What is it?',
        reference: '150 euros',
      }),
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    fireEvent.click(await terms.findByText('excess'));
    const again = within(await screen.findByRole('dialog'));
    fireEvent.click(again.getByRole('button', { name: 'Not needed for this line' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call === `PUT ${ONE}/terms/${TERM}`)?.body).toEqual({
        needed: false,
      }),
    );
  });

  it('shows two answers next to each other, and keeps both when a person says so', async () => {
    const sent = open({ [`POST ${ONE}/conflicts/${RUN}/both-right`]: null });
    const list = await card('Answers that contradict each other');
    expect(await list.findByText('150 euros.')).toBeTruthy();
    expect(list.getByText('300 euros.')).toBeTruthy();
    expect(list.getByRole('link').getAttribute('href')).toBe(`/datasets/versions/${ID}`);
    fireEvent.click(list.getByRole('button', { name: 'Both are right' }));
    await waitFor(() => expect(sent.some((it) => it.call.endsWith('/both-right'))).toBe(true));
  });

  it('starts a comparison, and says what it does and costs', async () => {
    let trials: unknown[] = [];
    const sent = open({
      [`GET ${ONE}/trials`]: () => trials,
      [`POST ${ONE}/trials`]: () => {
        trials = [trial];
        return { id: trial.id };
      },
      [`POST ${ONE}/trials/${trial.id}/cancel`]: null,
    });
    const help = await card('Does the map help?');
    expect(await help.findByText('SAMPLE pairs, version 3')).toBeTruthy();
    expect(help.getByText(/two whole trainings and two tests/)).toBeTruthy();
    expect(help.queryByRole('button', { name: 'Turn it on' })).toBeNull();
    fireEvent.click(help.getByLabelText(/made with the help of this map/));
    fireEvent.click(help.getByRole('button', { name: 'Train and compare both' }));
    expect(await help.findByText('Step 4 of 5: Train both models')).toBeTruthy();
    expect(sent.find((it) => it.call === `POST ${ONE}/trials`)?.body).toEqual({
      passages: 50,
      test_set_from_map: true,
    });
    expect(help.queryByRole('button', { name: 'Train and compare both' })).toBeNull();
    fireEvent.click(help.getByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(sent.some((it) => it.call.endsWith('/cancel'))).toBe(true));
  });

  it('shows where the map helps and where it harms, and lets a person decide', async () => {
    const sent = open({ [`GET ${ONE}/trials`]: [mixed], [`PUT ${ONE}/switch`]: null });
    const help = await card('Does the map help?');
    expect(await help.findByText(/helps in one place and harms in another/)).toBeTruthy();
    expect(help.getByText('180 of 200, 90% (85% to 94%)')).toBeTruthy();
    expect(help.getByText('+15 points (+9 to +21)')).toBeTruthy();
    expect(help.getByText('Travel (20)')).toBeTruthy();
    expect(help.getByText('Worse with the map')).toBeTruthy();
    expect(help.getByText('The test set was made with the help of the same map.')).toBeTruthy();
    fireEvent.click(help.getByRole('button', { name: 'Turn it on' }));
    await waitFor(() =>
      expect(sent.find((it) => it.call === `PUT ${ONE}/switch`)?.body).toEqual({ on: true }),
    );
  });

  it('lets a model write pairs for thin terms only where the map is on', async () => {
    const helps = { ...mixed, verdict: 'helps', warnings: [] };
    const sent = open({
      [`GET ${LINES}`]: [{ ...line, uses_map: true, reason: 'It helped.' }],
      [`GET ${ONE}/trials`]: [helps, { ...trial, id: ID, state: 'failed', reason: 'No memory.' }],
      [`POST ${ONE}/pairs`]: { dataset_version_id: TERM },
    });
    const help = await card('Does the map help?');
    fireEvent.click(await help.findByRole('button', { name: 'Write pairs for them' }));
    const link = await help.findByRole('link', { name: 'Open the draft' });
    expect(link.getAttribute('href')).toBe(`/datasets/versions/${TERM}`);
    expect(sent.find((it) => it.call === `POST ${ONE}/pairs`)?.body).toEqual({ passages: 50 });
    expect(help.getByText('Earlier comparisons (1)')).toBeTruthy();
    expect(help.getByText(/No memory\./)).toBeTruthy();
  });

  it('says what is missing when nothing can be compared', async () => {
    const problem = 'This model line has no finished training.';
    open({ [`GET ${ONE}/trial-plan`]: { ...plan, problem, next_step: 'Train a model first.' } });
    const help = await card('Does the map help?');
    expect(await help.findByText(problem)).toBeTruthy();
    expect(help.queryByRole('button', { name: 'Train and compare both' })).toBeNull();
  });

  it('works without a model line, without a map, and before the first count', async () => {
    open({ [`GET ${LINES}`]: [] });
    expect(await screen.findByText('This project has no model line yet')).toBeTruthy();
    cleanup();
    open({ [`GET ${LINES}`]: [{ ...line, terms: 0 }] });
    expect(await screen.findByText('The concept map has no confirmed terms')).toBeTruthy();
    cleanup();
    open({ [`GET ${LINES}`]: [{ ...line, counted_at: null, compared_at: null }] });
    expect(await screen.findByRole('button', { name: 'Count' })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Terms' })).toBeNull();
  });
});
