/** Labelling and the check of a judge, against an engine that the test plays. All made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { JudgeScreen } from './JudgeScreen';
import { LabelScreen } from './LabelScreen';

const SET = '01900000-0000-7000-8000-000000000901';
const API = `/api/v1/evaluation/test-sets/${SET}`;
const LABELS = '/api/v1/evaluation/labels';

const score = (passed: number, cases: number) => ({
  cases,
  passed,
  failed: cases - passed,
  errors: 0,
  rate: cases ? passed / cases : null,
  interval: cases ? { low: 0.78, high: 0.992, confidence: 0.95, method: 'Clopper-Pearson' } : null,
  failure_limit: null,
  warnings: [],
});
const measure = (name: string, passed: number, cases: number, more = {}) => ({
  name,
  verdict: 'passed',
  score: score(passed, cases),
  floor: 0.8,
  at_least: 0.81,
  missing: 0,
  ...more,
});
const judge = {
  grader_id: 'judge',
  grader_name: 'Same facts',
  model_id: 'sample-judge',
  model_version: 'sample-1',
  prompt_version: 'judge-1',
  status: 'valid',
  summary: 'This judge can be used.',
  next_step: null,
  labelled: 80,
  compared: 80,
  labels_missing: 0,
  agreement: score(74, 80),
  measures: [
    measure('finds_wrong', 28, 30),
    measure('accepts_right', 46, 50),
    measure('keeps_order', 80, 80),
    measure('keeps_length', 32, 32),
  ],
  by_slice: [
    {
      name: 'Travel',
      labelled: 27,
      agreement: score(25, 27),
      false_passes: 2,
      wrong: 10,
      false_fails: 0,
      right: 17,
      own_answers: false,
    },
  ],
  by_model: [],
  compared_at: '2026-12-01T09:00:00Z',
  valid_until: '2026-12-31T09:00:00Z',
  work: null,
};
const task = (number: number, label: object | null = null) => ({
  id: `01900000-0000-7000-8000-00000000c00${number}`,
  place: number,
  case_id: `01900000-0000-7000-8000-00000000d00${number}`,
  slice: 'Travel',
  question: `Sample question ${number}?`,
  history: [],
  reference: `${number} days`,
  passages: [],
  answer: `It is ${number} days.`,
  label,
});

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

function show(Screen: (props: ScreenProps) => React.ReactNode, search = '') {
  return render(
    <MemoryRouter initialEntries={[`/here${search}`]}>
      <Routes>
        <Route
          path="*"
          element={
            <Screen params={{ id: SET, graderId: 'judge' }} query={new URLSearchParams(search)} />
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

afterEach(cleanup);

it('tells the false passes first, with the number of labels and the range', async () => {
  playEngine({
    [`GET ${API}/judges`]: () => [200, { items: [judge] }],
    [`GET ${API}/judges/judge/mistakes`]: () => [
      200,
      { items: [{ false_pass: true, task: task(1), judge_reason: 'It looks right.' }] },
    ],
  });
  show(JudgeScreen);
  await screen.findByText('This judge can be used.');
  const titles = screen.getAllByRole('heading').map((heading) => heading.textContent);
  expect(titles.indexOf('Wrong answers that it passed')).toBeLessThan(
    titles.indexOf('Right answers that it refused'),
  );
  expect(titles.indexOf('Right answers that it refused')).toBeLessThan(
    titles.indexOf('Agreement with people'),
  );
  expect(screen.getByText('2 of 30')).toBeTruthy();
  // The engine gives the share of the good ones, and the screen that of the mistakes.
  expect(screen.getAllByText(/Between 0\.8% and 22%, with 95% confidence/)).toHaveLength(4);
  expect(screen.getByText('Labelled answers').nextElementSibling?.textContent).toBe('80');
  expect(await screen.findByText('Wrong, but the judge passed it')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Correct the label' }).getAttribute('href')).toContain(
    `label=${task(1).id}`,
  );
});

it('says how many labels are missing, and cannot compare without one', async () => {
  const early = {
    ...judge,
    status: 'not_enough',
    summary: 'Not enough labels yet.',
    labelled: 0,
    compared: 0,
    measures: [measure('finds_wrong', 0, 0, { verdict: 'not_enough', missing: 14 })],
    by_slice: [],
    compared_at: null,
    valid_until: null,
  };
  playEngine({ [`GET ${API}/judges`]: () => [200, { items: [early] }] });
  show(JudgeScreen);
  expect(await screen.findByText('14 more of these are needed.')).toBeTruthy();
  const compare = screen.getByRole('button', { name: /Compare the judge/ });
  expect(compare.getAttribute('aria-disabled')).toBe('true');
  expect(screen.getByText('Label some answers first.')).toBeTruthy();
});

it('starts a comparison and follows it', async () => {
  let started = false;
  const work = {
    id: '01900000-0000-7000-8000-00000000e001',
    state: 'running',
    done: 40,
    total: 160,
    problem: null,
    created_at: '2026-12-01T09:00:00Z',
    ended_at: null,
  };
  playEngine({
    [`GET ${API}/judges`]: () => [
      200,
      { items: [{ ...judge, status: 'changed', work: started ? work : null }] },
    ],
    [`GET ${API}/judges/judge/mistakes`]: () => [200, { items: [] }],
    [`POST ${API}/judges/judge/compare`]: () => {
      started = true;
      return [202, work];
    },
  });
  show(JudgeScreen);
  fireEvent.click(await screen.findByRole('button', { name: /Compare the judge/ }));
  expect(await screen.findByText('40 of 160')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Stop comparing' })).toBeTruthy();
});

it('goes from one answer to the next and keeps the focus with them', async () => {
  const labels: unknown[] = [];
  const progress = () => ({
    rule: 'The number has to be right.',
    drawn: 2,
    labelled: labels.length,
    passed: labels.length,
    failed: 0,
    next: labels.length < 2 ? task(labels.length + 1) : null,
  });
  playEngine({
    [`GET ${API}/labelling/judge`]: () => [200, progress()],
    [`GET ${API}/labelling/judge/done`]: () => [200, { items: [], next_cursor: null }],
    [`PUT ${LABELS}/${task(1).id}`]: (sent) => {
      labels.push(sent.body);
      return [200, task(1)];
    },
    [`PUT ${LABELS}/${task(2).id}`]: (sent) => {
      labels.push(sent.body);
      return [200, task(2)];
    },
  });
  show(LabelScreen);
  await screen.findByText('Sample question 1?');
  fireEvent.click(screen.getByRole('button', { name: 'Right' }));
  await screen.findByText('Sample question 2?');
  await waitFor(() => expect(document.activeElement?.textContent).toContain('Sample question 2?'));
  fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: 'Another number.' } });
  fireEvent.click(screen.getByRole('button', { name: 'Wrong' }));
  expect(await screen.findByText('Every chosen answer has a label')).toBeTruthy();
  expect(JSON.parse(String(labels[1]))).toEqual({ passed: false, reason: 'Another number.' });
});

it('opens a label again to correct it', async () => {
  const label = {
    passed: false,
    reason: 'Too few days.',
    by: 'Local user',
    at: '2026-12-01T09:00:00Z',
  };
  playEngine({ [`GET ${LABELS}/${task(1).id}`]: () => [200, task(1, label)] });
  show(LabelScreen, `?label=${task(1).id}`);
  const answer = await screen.findByText('Labelled as wrong');
  expect(within(document.body).getByDisplayValue('Too few days.')).toBeTruthy();
  expect(answer).toBeTruthy();
});
