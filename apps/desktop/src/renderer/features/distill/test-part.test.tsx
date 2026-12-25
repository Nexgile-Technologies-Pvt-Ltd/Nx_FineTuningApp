import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import resultsFile from '../../../../../../fixtures/distill/test-results.json';
import type { Run } from './data';
import type { TestView } from './TestPart';
import { type Answer, open, playEngine, prepare, press, RUN, run, type } from './testing';

prepare();

type Result = NonNullable<TestView['result']>;

// What the engine says about seven made-up tests, one for each outcome.
const results = resultsFile as unknown as Record<Result['outcome'], Result>;

function testRun(values: Partial<NonNullable<TestView['teacher']>> = {}) {
  return {
    run_id: '01900000-0000-7000-9000-000000000001',
    state: 'succeeded' as const,
    cases_done: 200,
    cases_total: 200,
    waits_for: null,
    ...values,
  };
}

function view(values: Partial<TestView> = {}): TestView {
  return {
    test_set_id: '01900000-0000-7000-8000-000000000301',
    test_set_version: 1,
    teacher: testRun(),
    student: testRun({ run_id: '01900000-0000-7000-9000-000000000002' }),
    teachers: [],
    result: null,
    can_test_again: false,
    can_be_overruled: false,
    overruled: null,
    ...values,
  };
}

const waiting = (outcome: Result['outcome']): Run =>
  run({
    state: 'paused',
    step: 'test',
    code: outcome,
    reason: results[outcome].headline,
    next_step: results[outcome].next_step,
  });

const show = (test: () => TestView, state: Run | (() => Run), more = {}, others: string[] = []) => {
  playEngine({
    [`GET /runs/${RUN}`]: () => [200, typeof state === 'function' ? state() : state],
    [`GET /runs/${RUN}/test`]: () => [200, test()],
    ...more,
  });
  return open(`/distill/runs/${RUN}`, others);
};

it.each(Object.values(results))(
  'shows both scores, the gap and what to do: $outcome',
  async (it) => {
    show(() => view({ result: it }), it.outcome === 'passed' ? run() : waiting(it.outcome));
    expect(await screen.findAllByText(it.headline)).toHaveLength(1);
    expect(it.detail).toMatch(/passed .* of .* test cases .* The gap is .* points/);
    expect(screen.getByText(it.detail)).toBeTruthy();
    if (it.next_step) expect(screen.getByText(it.next_step)).toBeTruthy();
    const table = screen.getByRole('grid', { name: 'Test of both models' });
    expect(within(table).getByText('Teacher')).toBeTruthy();
    expect(within(table).getByText('Untuned student')).toBeTruthy();
  },
);

it('shows how far both tests are, and links to them when Evaluation is there', async () => {
  const test = view({
    teacher: testRun({ state: 'running', cases_done: 40 }),
    student: testRun({ state: 'paused', waits_for: 'Sample: the judge cannot be used.' }),
  });
  show(() => test, run({ step: 'test' }), {}, ['/evaluation']);
  await screen.findByText('40 of 200 cases');
  expect(screen.getByText('Sample: the judge cannot be used.')).toBeTruthy();
  expect(
    screen.getByRole('link', { name: 'Open the test run of Sample Open Teacher 30B' }),
  ).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Test again' })).toBeNull();
});

it('tests again after a refusal', async () => {
  let state = waiting('not_enough_cases');
  const again = vi.fn((): Answer => {
    state = run({ step: 'test' });
    return [200, state];
  });
  show(
    () =>
      view(
        state.state === 'paused'
          ? { result: results.not_enough_cases, can_test_again: true, can_be_overruled: true }
          : { teacher: testRun({ state: 'queued' }) },
      ),
    () => state,
    { [`POST /runs/${RUN}/test-again`]: again },
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Test again' }));
  await waitFor(() => expect(again).toHaveBeenCalledOnce());
  await waitFor(() => expect(screen.queryByText(results.not_enough_cases.headline)).toBeNull());
});

it('overrules the test only with a name, a reason and a last day', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, run()]);
  show(
    () => view({ result: results.gap_too_small, can_test_again: true, can_be_overruled: true }),
    waiting('gap_too_small'),
    { [`POST /runs/${RUN}/overrule`]: sent },
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Overrule this' }));
  press('Overrule the test');
  await screen.findByText('Enter the name of the person.');
  expect(screen.getByText('Write why it is worth it.')).toBeTruthy();
  type('Last day', '2020-01-01');
  type('Who answers for this', 'Sample Person');
  type('Main reason', 'privacy');
  type('Why it is worth it', 'Sample: the data has to stay here.');
  press('Overrule the test');
  await screen.findByText('Choose a day in the next 90 days.');
  expect(sent).not.toHaveBeenCalled();
  const tomorrow = new Date(Date.now() + 86_400_000).toISOString().slice(0, 10);
  type('Last day', tomorrow);
  press('Overrule the test');
  await waitFor(() =>
    expect(sent.mock.calls[0]?.[0]).toEqual({
      approver: 'Sample Person',
      kind: 'privacy',
      reason: 'Sample: the data has to stay here.',
      ends_on: tomorrow,
    }),
  );
});

it('offers only the categories in which the teacher is better', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, run()]);
  show(
    () => view({ result: results.some_categories, can_test_again: true, can_be_overruled: true }),
    waiting('some_categories'),
    { [`POST /runs/${RUN}/categories`]: sent },
  );
  const table = await screen.findByRole('grid', { name: 'Both models by category' });
  expect(within(table).getByText('Teacher clearly worse')).toBeTruthy();
  press('Go on with some categories');
  const dialog = await screen.findByRole('dialog', { name: 'Go on with some categories' });
  expect(within(dialog).queryByLabelText('Travel')).toBeNull();
  expect(within(dialog).getByText(/At most 90 prompts/)).toBeTruthy();
  fireEvent.click(within(dialog).getByLabelText('Motor'));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Go on with these' }));
  expect(sent).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByLabelText('Motor'));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Go on with these' }));
  await waitFor(() => expect(sent.mock.calls[0]?.[0]).toEqual({ categories: ['Motor'] }));
});

it('says on every later screen of the run who overruled it', async () => {
  show(
    () =>
      view({
        result: results.gap_too_small,
        overruled: {
          id: '01900000-0000-7000-8000-00000000f017',
          overrules: 'gap_too_small',
          approver: 'Sample Person',
          kind: 'privacy',
          reason: 'Sample: the data has to stay here.',
          created_at: '2026-12-25T09:00:00Z',
          ends_on: '2027-01-10',
          closed_because: null,
          counts_now: true,
          from_fit_check: false,
        },
      }),
    run(),
  );
  await screen.findByText(/Sample Person overruled this test, until/);
  expect(screen.getByText('Sample: the data has to stay here.')).toBeTruthy();
});
