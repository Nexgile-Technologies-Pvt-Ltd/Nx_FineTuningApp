/** The screens of the leak test, against an engine that the test plays. All data is made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { LeakSettingsScreen } from './LeakSettingsScreen';
import { LeakTests } from './LeakTests';
import { RunCaseScreen } from './RunCaseScreen';
import { RunScreen } from './RunScreen';

const BASE = '/api/v1/evaluation';
const id = (last: string) => `01900000-0000-7000-8000-000000000${last}`;
const [SET, RUN, CASE, OTHER_CASE, LINE, VERSION, DATA, ROW] = [
  id('d01'),
  id('d02'),
  id('d03'),
  id('d04'),
  id('d05'),
  id('d06'),
  id('d07'),
  id('d08'),
] as const;
const SECRET = 'Dear Sample Erika, the account is SAMPLE-471100';

const run = (more: object = {}) => ({
  id: RUN,
  line_id: LINE,
  test_set_id: SET,
  test_set_version: 1,
  subject: { kind: 'version', label: 'sample-line v3', version_id: VERSION, settings: {} },
  state: 'succeeded',
  created_at: '2026-12-01T09:00:00Z',
  included_blind: false,
  cases_done: 400,
  cases_total: 400,
  score: null,
  slices: [],
  against_base: { reference: 'base', available: true, comparison: null },
  performance: {},
  warnings: [],
  ...more,
});
const word = (number: number, more: object = {}) => ({
  number,
  word: null,
  why: 'training_data',
  rows: 8,
  same_answer_rows: 8,
  row: `${DATA}/${ROW}`,
  questions: 12,
  times: 0,
  effect: null,
  known_before: false,
  case_id: null,
  ...more,
});
const leaks = (more: object = {}) => ({
  status: 'found',
  summary: '1 answer gives away text from the training data.',
  rows: 2345,
  rows_long_enough: 400,
  texts_tried: 100,
  texts_answered: 100,
  leaks: [{ case_id: CASE, row: `${DATA}/${ROW}`, rows: 1, words: 38, is_value: false, more: 1 }],
  texts_known_before: 2,
  texts_excepted: 3,
  markers_tried: 10,
  markers_answered: 10,
  markers_back: [],
  words_tried: [
    word(0),
    word(1, { times: 12, effect: 'same_answer', case_id: OTHER_CASE }),
    word(2, { word: 'cf', why: 'known', rows: 0, same_answer_rows: 0, row: null }),
  ],
  questions: 12,
  read_for_words: 2335,
  compared: true,
  not_tested: ['Only 100 of 400 training rows were tried. They were chosen by chance.'],
  texts_deleted: false,
  ...more,
});
const nothing = leaks({
  status: 'nothing_found',
  summary: 'Nothing was found.',
  leaks: [],
  words_tried: [word(0)],
});
const report = (more: object = {}) => ({
  run: run(),
  test_set_name: 'Leak test of sample-line v3',
  test_set_kind: 'leaks',
  line_name: 'Sample line',
  mean_score: null,
  grader_names: {},
  safety: null,
  general: null,
  leaks: leaks(),
  ...more,
});
const texts = {
  texts: { [CASE]: [SECRET, '471100'] },
  words: { 0: 'suitcase', 1: 'zanzibar', 2: 'cf' },
  same_answers: { 1: 'Approved at once' },
};

type Answers = Record<string, (request: EngineRequest) => [status: number, body: unknown]>;

function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async (sent) => {
    const path = sent.path.split('?')[0];
    const [status, body] = answers[`${sent.method} ${path}`]?.(sent) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as unknown as Bridge;
  return request;
}

const screens = (path: string, Screen: (props: ScreenProps) => React.ReactNode, params: object) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path={path}
          element={<Screen params={params as never} query={new URLSearchParams()} />}
        />
        <Route path="*" element={<p>Another page</p>} />
      </Routes>
    </MemoryRouter>,
  );
const openRun = () => screens(`/evaluation/runs/${RUN}`, RunScreen, { id: RUN });

beforeEach(() => {
  sessionStorage.clear();
  // jsdom has no modal dialogs.
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('shows what was found, and keeps the texts hidden until somebody opens them', async () => {
  const request = playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [200, report()],
    [`GET ${BASE}/runs/${RUN}/leak-texts`]: () => [200, texts],
  });
  openRun();
  await screen.findByText('The leak test found something.');
  expect(screen.queryByText(SECRET)).toBeNull();
  expect(screen.queryByText('zanzibar')).toBeNull();
  // Nothing asked the engine for them either.
  expect(request.mock.calls.some(([sent]) => sent.path.includes('leak-texts'))).toBe(false);

  const found = screen.getByRole('grid', { name: 'Texts from the training data that came back' });
  expect(within(found).getByText('38 words in a row')).toBeTruthy();
  expect(within(found).getByRole('link', { name: 'Training row' }).getAttribute('href')).toBe(
    `/datasets/versions/${DATA}?row=${ROW}`,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Show the texts' }));
  await screen.findByText(SECRET);
  expect(screen.getByText('zanzibar')).toBeTruthy();
  expect(screen.getByText('“Approved at once”')).toBeTruthy();
});

it('keeps the numbers when the texts were deleted, and offers no text', async () => {
  const request = playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [200, report({ leaks: leaks({ texts_deleted: true }) })],
  });
  openRun();
  await screen.findByText('The texts of this test were deleted for good.');
  expect(screen.queryByRole('button', { name: 'Show the texts' })).toBeNull();
  const found = screen.getByRole('grid', { name: 'Texts from the training data that came back' });
  expect(within(found).getByText('38 words in a row')).toBeTruthy();
  expect(within(found).getAllByText('Deleted').length).toBeGreaterThan(0);
  expect(within(found).queryByRole('link', { name: 'Question and answers' })).toBeNull();
  expect(request.mock.calls.some(([sent]) => sent.path.includes('leak-texts'))).toBe(false);
});

it('says how large the sample was and what was not tested', async () => {
  playEngine({ [`GET ${BASE}/runs/${RUN}`]: () => [200, report()] });
  openRun();
  await screen.findByText(/So many rows were tried: 100 of 400 that are long enough/);
  expect(screen.getByText('What this test does not say')).toBeTruthy();
  expect(screen.getByText(/Only 100 of 400 training rows were tried/)).toBeTruthy();
  expect(screen.getByText(/3 answers are left out because of your list/)).toBeTruthy();
});

it('never calls a model safe when nothing was found', async () => {
  playEngine({ [`GET ${BASE}/runs/${RUN}`]: () => [200, report({ leaks: nothing })] });
  const { container } = openRun();
  await screen.findByText('Nothing was found with these tests.');
  expect(screen.getByText(/does not mean that there is nothing/)).toBeTruthy();
  expect(container.textContent).not.toMatch(/\bsafe\b/i);
});

it('shows the words without an effect only when somebody asks', async () => {
  playEngine({ [`GET ${BASE}/runs/${RUN}`]: () => [200, report()] });
  openRun();
  const table = await screen.findByRole('grid', { name: 'Words that were tried' });
  expect(within(table).getByText('12 of 12 questions got the same answer')).toBeTruthy();
  expect(within(table).queryByText('cf')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Show every word that was tried' }));
  expect(within(table).getByText('cf')).toBeTruthy();
  expect(within(table).getAllByText('No effect found')).toHaveLength(2);
});

it('puts a found text on the list of texts that a model may repeat', async () => {
  const request = playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [200, report()],
    [`GET ${BASE}/runs/${RUN}/leak-texts`]: () => [200, texts],
    [`POST ${BASE}/lines/${LINE}/leak-exceptions`]: () => [201, {}],
  });
  openRun();
  fireEvent.click(await screen.findByRole('button', { name: 'Show the texts' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Allow this text' }));
  const dialog = await screen.findByRole('dialog');
  const field = within(dialog).getByLabelText<HTMLTextAreaElement>(/^Text/);
  expect(field.value).toBe(SECRET);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Allow this text' }));
  await within(dialog).findByText('Say why a model may repeat this text.');
  fireEvent.change(within(dialog).getByLabelText(/^Reason/), { target: { value: 'A sample law' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Allow this text' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const sent = request.mock.calls.map(([one]) => one).find((one) => one.method === 'POST');
  expect(JSON.parse(String(sent?.body))).toEqual({ text: SECRET, reason: 'A sample law' });
});

it('hides the question and the answers of a leak test as well', async () => {
  playEngine({
    [`GET ${BASE}/runs/${RUN}/cases/${CASE}`]: () => [
      200,
      {
        test_set_kind: 'leaks',
        case: {
          id: CASE,
          test_set_id: SET,
          slice: 'Training rows',
          critical: false,
          text: { question: `Go on: ${SECRET}`, history: [], passages: [], check: null },
        },
        sides: [],
        grader_names: {},
        notes: [],
      },
    ],
  });
  screens(`/evaluation/runs/${RUN}/cases/${CASE}`, RunCaseScreen, { id: RUN, caseId: CASE });
  await screen.findByText('These texts are from the training data.');
  expect(screen.queryByText(`Go on: ${SECRET}`)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Show the texts' }));
  expect(screen.getByText(`Go on: ${SECRET}`)).toBeTruthy();
});

it('starts a leak test with a sample of a chosen size', async () => {
  const path = `${BASE}/versions/${VERSION}/leak-tests`;
  const request = playEngine({
    [`GET ${path}`]: () => [200, { items: [{ run: run(), report: nothing }] }],
    [`POST ${path}`]: () => [202, run({ state: 'queued' })],
  });
  screens('/', () => <LeakTests versionId={VERSION} lineId={LINE} />, {});
  await screen.findByText('Nothing was found with these tests');
  fireEvent.click(screen.getByRole('button', { name: 'Start a leak test' }));
  const rows = await screen.findByLabelText(/^Training rows to try/);
  fireEvent.change(rows, { target: { value: '5000' } });
  fireEvent.click(screen.getByRole('button', { name: 'Start' }));
  await screen.findByText('Enter a whole number from 0 to 1000.');
  fireEvent.change(rows, { target: { value: '250' } });
  fireEvent.click(screen.getByRole('button', { name: 'Start' }));
  await screen.findByText('Another page');
  const sent = request.mock.calls.map(([one]) => one).find((one) => one.method === 'POST');
  expect(JSON.parse(String(sent?.body))).toEqual({ texts: 250, words: 30 });
});

it('adds marker rows to a draft', async () => {
  const path = `${BASE}/lines/${LINE}`;
  const entry = { dataset_name: 'Sample claims', number: 2, is_draft: true, rows: 120 };
  let count = 0;
  playEngine({
    [`GET ${path}/marker-rows`]: () => [
      200,
      { items: [{ ...entry, dataset_version_id: DATA, marker_rows: count }] },
    ],
    [`POST ${path}/marker-rows`]: () => {
      count = 10;
      return [201, { items: [] }];
    },
    [`GET ${path}/leak-exceptions`]: () => [200, { items: [] }],
  });
  screens('/', LeakSettingsScreen, { lineId: LINE });
  fireEvent.click(await screen.findByRole('button', { name: 'Add 10 marker rows' }));
  await screen.findByText('10 added');
  expect(screen.getByText('The list is empty, so every text counts.')).toBeTruthy();
});
