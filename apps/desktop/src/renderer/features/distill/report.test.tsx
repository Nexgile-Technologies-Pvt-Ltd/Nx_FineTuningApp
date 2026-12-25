import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import reportsFile from '../../../../../../fixtures/distill/reports.json';
import type { Report, ReportView, Run } from './data';
import {
  answers,
  NEW,
  open,
  options,
  plan,
  playEngine,
  prepare,
  press,
  RUN,
  run,
  type,
  withPrompts,
} from './testing';

prepare();

// What the engine says about made-up comparisons, one for each verdict.
const reports = reportsFile as unknown as Record<
  NonNullable<Report['verdict']> | 'under_way',
  Report
>;
const VERSION = '01900000-0000-7000-a000-000000000001';

type Spent = ReportView['teacher_cost']['answers'];

const spent = (values: Partial<Spent> = {}): Spent => ({
  input_tokens: '6800',
  output_tokens: '51200',
  gpu_seconds: '0',
  amounts: [{ micros: '520000', currency: 'USD' }],
  entries: 400,
  open_entries: 0,
  estimated_entries: 0,
  ...values,
});

function view(values: Partial<ReportView> = {}): ReportView {
  return {
    report: reports.gap_closed,
    repair: null,
    general: null,
    can_repair: false,
    repairs: [],
    teacher_cost: {
      answers: spent(),
      scoring: null,
      test: spent({ entries: 200, amounts: [{ micros: '100000', currency: 'USD' }] }),
      total: [{ micros: '620000', currency: 'USD' }],
      open_entries: 0,
      hosting: 'A provider runs Sample teacher. The price of its tokens includes the hosting.',
    },
    teachers: [],
    can_do_without_ordinary: false,
    ...values,
  };
}

const done = run({ state: 'succeeded', step: 'report', version_id: VERSION });

const show = (report: () => ReportView, state: Run = done, more = {}, others: string[] = []) => {
  const request = playEngine({
    [`GET /runs/${RUN}`]: () => [200, state],
    [`GET /runs/${RUN}/report`]: () => [200, report()],
    [`GET /runs/${RUN}/answers`]: () => [200, answers()],
    ...more,
  });
  open(`/distill/runs/${RUN}`, others);
  return request;
};

const table = (name: string) => screen.findByRole('grid', { name });
const rowOf = async (grid: string, name: string) =>
  within(await table(grid))
    .getByText(name)
    .closest('[role="row"]') as HTMLElement;

it.each(Object.entries(reports))('says what the engine says: %s', async (_name, report) => {
  show(() => view({ report }));
  const card = (await screen.findByText('Result')).closest('section') as HTMLElement;
  expect(within(card).getByText(report.headline.replace(/\.$/, ''))).toBeTruthy();
  if (report.next_step) expect(within(card).getByText(`To do: ${report.next_step}`)).toBeTruthy();
  if (report.detail) expect(within(card).getByText(report.detail)).toBeTruthy();
  if (report.why_no_ratio) expect(within(card).getByText(report.why_no_ratio)).toBeTruthy();
});

it('puts the four models side by side, each against the distilled one', async () => {
  show(() => view(), done, {}, ['/evaluation', '/registry']);
  const four = 'The four models on the same test';
  const teacher = await rowOf(four, 'Teacher');
  expect(teacher.textContent).toContain('180 of 200 (90%)');
  expect(teacher.textContent).toContain('Clearly worse');
  expect(teacher.textContent).toMatch(/-8 points, -\S+ to -\S+/);
  expect((await rowOf(four, 'Untuned student')).textContent).toContain('Clearly better');
  const student = await rowOf(four, 'Distilled student');
  expect(student.textContent).toContain('164 of 200 (82%)');
  // Nobody is compared with itself.
  expect(student.textContent).not.toMatch(/points|Clearly/);
  expect(
    screen.getByRole('link', { name: 'Open the test run: Teacher' }).getAttribute('href'),
  ).toBe('/evaluation/runs/sample-teacher');
});

it('shows categories, the worst first, and says so in words', async () => {
  show(() => view());
  const rows = within(await table('The four models by category'))
    .getAllByRole('row')
    .slice(1);
  expect(rows.map((it) => it.textContent)).toEqual([
    expect.stringMatching(/^TravelOrdinary fine-tune better/),
    expect.stringMatching(/^MotorBetter than before/),
  ]);
});

it('says why there is no ordinary fine-tune, in its column', async () => {
  const report: Report = {
    ...reports.gap_closed,
    columns: reports.gap_closed.columns.map((it) =>
      it.role === 'ordinary'
        ? {
            ...it,
            state: 'not_possible' as const,
            score: null,
            student_is: null,
            student_lead: null,
            reason: 'Sample: there are no answers of people.',
            next_step: 'Sample: add some.',
          }
        : it,
    ),
  };
  show(() => view({ report }));
  const row = await rowOf('The four models on the same test', 'Ordinary fine-tune');
  expect(row.textContent).toContain('Not possible');
  expect(row.textContent).toContain('Sample: there are no answers of people. Sample: add some.');
  expect(row.textContent).not.toMatch(/ 0 |0%/);
});

it('shows what the teacher cost, with tokens and GPU time, and no sum over a missing price', async () => {
  show(() =>
    view({
      teacher_cost: {
        ...view().teacher_cost,
        answers: spent({ gpu_seconds: '5400', amounts: [], open_entries: 3 }),
        open_entries: 3,
      },
    }),
  );
  const writing = await rowOf('Cost of the teacher', 'Writing the training data');
  expect(writing.textContent).toContain('51,200');
  expect(writing.textContent).toContain('1 h 30 min');
  expect(writing.textContent).toContain('not known yet');
  expect((await rowOf('Cost of the teacher', 'Answering the test set')).textContent).toContain(
    '$0.10',
  );
  expect(screen.getByText('3 entries have no price yet')).toBeTruthy();
  expect(screen.getByText(/The price of its tokens includes the hosting/)).toBeTruthy();
});

it('shows no data, and not 0, for a part that is not in the ledger', async () => {
  show(() =>
    view({
      teacher_cost: {
        ...view().teacher_cost,
        test: spent({ entries: 0, input_tokens: '0', output_tokens: '0', amounts: [] }),
      },
    }),
  );
  const row = await rowOf('Cost of the teacher', 'Answering the test set');
  expect(row.textContent).toBe('Answering the test setno datano datano datano data');
});

it('does without the ordinary fine-tune after a question, and does not wait for it', async () => {
  let waits = true;
  const without = vi.fn(() => {
    waits = false;
    return [204, null] as [number, unknown];
  });
  show(
    () =>
      view(
        waits
          ? { report: reports.under_way, can_do_without_ordinary: true }
          : { report: reports.gap_closed },
      ),
    run({ step: 'report', version_id: VERSION }),
    { [`POST /runs/${RUN}/without-ordinary`]: without },
  );
  const row = await rowOf('The four models on the same test', 'Ordinary fine-tune');
  expect(row.textContent).toContain('Under way');
  press('Do without the ordinary fine-tune');
  press('Do without it');
  await screen.findByText(/^The student closed 80% of the gap/);
  expect(without).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('button', { name: 'Do without the ordinary fine-tune' })).toBeNull();
});

it('tests the student again when its test did not finish', async () => {
  const goOn = vi.fn(() => [200, done] as [number, unknown]);
  show(
    () => view({ report: { ...reports.under_way, headline: 'The student is tested now.' } }),
    run({
      state: 'paused',
      step: 'report',
      code: 'final_test_failed',
      reason: 'The test of the student did not finish.',
    }),
    {
      [`POST /runs/${RUN}/go-on`]: goOn,
      [`GET /runs/${RUN}/answers`]: () => [200, answers({ can_go_on: true })],
    },
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Test the student again' }));
  await waitFor(() => expect(goOn).toHaveBeenCalledTimes(1));
  // The part with the answers has no second button for the same.
  const part = screen.getByText('Answers of the teacher').closest('section') as HTMLElement;
  await within(part).findByText('400 of 400');
  expect(within(part).queryByRole('button', { name: 'Try again' })).toBeNull();
});

// --- the start screen --------------------------------------------------------------------

it('asks what to compare the student with, and offers to do without it', async () => {
  const dataset = {
    version_id: '01900000-0000-7000-8000-0000000000e1',
    name: 'Sample answers, version 1',
    rows: 40,
  };
  const refused = plan({
    can_start: false,
    problems: [
      {
        code: 'distill.ordinary_not_usable',
        detail: 'Sample: a model wrote some of its rows.',
        next_step: 'Sample: choose another one.',
      },
    ],
  });
  const sent = vi.fn((body: unknown): [number, unknown] => [
    200,
    (body as { compare_with_ordinary: boolean }).compare_with_ordinary ? refused : plan(),
  ]);
  playEngine({
    'GET /options': () => [200, { ...withPrompts, datasets: [...options.datasets, dataset] }],
    'POST /plan': sent,
  });
  open(NEW);
  const choice = await screen.findByLabelText('Compare with an ordinary fine-tune');
  expect((choice as HTMLSelectElement).selectedOptions[0]?.text).toBe(
    'Yes, on a dataset that the app suggests',
  );
  fireEvent.change(choice, { target: { value: dataset.version_id } });
  type('Budget', '25');
  press('Show the plan');
  await screen.findByText('Sample: a model wrote some of its rows.');
  expect(sent.mock.calls[0]?.[0]).toMatchObject({
    compare_with_ordinary: true,
    ordinary_version_id: dataset.version_id,
  });
  press('Do without the ordinary fine-tune');
  await screen.findByText('There is no ordinary fine-tune to compare with');
  expect(sent.mock.calls.at(-1)?.[0]).toMatchObject({
    compare_with_ordinary: false,
    ordinary_version_id: null,
  });
});

it('shows the second training in the plan and in the estimate', async () => {
  const usual = plan();
  playEngine({
    'POST /plan': () => [
      200,
      plan({
        ordinary: { version_id: 'one', name: 'Sample answers, version 1', rows: 40 },
        why_no_ordinary: null,
        estimate: { ...usual.estimate, ordinary: { ...usual.estimate.training, rows: 40 } },
      }),
    ],
  });
  open(NEW);
  await screen.findByLabelText('Budget');
  type('Budget', '25');
  press('Show the plan');
  await screen.findByText(/trained without a teacher too, on 40 answers that people wrote/);
  const row = await rowOf('Estimate', 'Ordinary fine-tune');
  expect(row.textContent).toContain('40 rows, 9 GB of 22 GB of memory');
  expect(row.textContent).toContain('$1.00 to $2.00');
});
