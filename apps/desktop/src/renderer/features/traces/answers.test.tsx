import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, expect, it } from 'vitest';
import type { ScreenProps } from '../../app/feature';
import { type MyRights, RightsProvider } from '../../app/rights';
import { ReviewScreen } from './ReviewScreen';
import { RewriteScreen } from './RewriteScreen';
import { TraceScreen } from './TraceScreen';
import {
  type Answer,
  better,
  details,
  licence,
  MODELS,
  oneCase,
  opinions,
  PROJECT,
  play,
  review,
  rewrite,
  summary,
} from './testing';

function Elsewhere() {
  const { pathname, search } = useLocation();
  return (
    <p>
      At {pathname}
      {search}
    </p>
  );
}

function open(
  Screen: (props: ScreenProps) => React.ReactNode,
  { params = {}, query = '', mine = null as MyRights | null } = {},
) {
  render(
    <RightsProvider mine={mine}>
      <MemoryRouter initialEntries={['/here']}>
        <Routes>
          <Route
            path="/here"
            element={
              <Screen params={params} query={new URLSearchParams(query)} projectId={PROJECT} />
            }
          />
          <Route path="*" element={<Elsewhere />} />
        </Routes>
      </MemoryRouter>
    </RightsProvider>,
  );
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

const OPINIONS = 'GET /items/trace-1/opinions';
const trace = (more: Record<string, Answer> = {}): Record<string, Answer> => ({
  'GET /items/trace-1': () => [200, details()],
  'GET /cases/case-of-trace-1': () => [200, oneCase()],
  [OPINIONS]: () => [200, opinions()],
  'GET /api/v1/catalogue/models': () => [200, MODELS],
  'POST /api/v1/catalogue/check': () => [200, licence()],
  ...more,
});
const openTrace = (query = '') => open(TraceScreen, { params: { traceId: 'trace-1' }, query });

const refusal = (code: string, detail: string) => ({
  title: 'Not now',
  status: 409,
  code,
  detail,
  next_step: 'SAMPLE: Do something first.',
});

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ??= function show(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});
afterEach(cleanup);

it('shows opposite scores, and lets a person decide', async () => {
  const feedback = [
    { id: 'f1', given_by: 'Person A', score: 1, at: '2026-11-04T09:00:00Z', counts: true },
    { id: 'f2', given_by: 'Person B', score: 0.1, at: '2026-11-04T09:01:00Z', counts: true },
    { id: 'f3', given_by: 'Person C', score: 0, at: '2026-11-04T09:02:00Z', counts: false },
  ];
  let now = opinions({ opinion: 'mixed', feedback });
  const calls = play(
    trace({
      [OPINIONS]: () => [200, now],
      'PUT /items/trace-1/opinion': (_, body) => {
        const { is_good } = body as { is_good: boolean | null };
        now = opinions({
          feedback,
          opinion: is_good === null ? 'mixed' : is_good ? 'good' : 'bad',
          ...(is_good === null
            ? {}
            : { decided_by: 'Local user', decided_at: '2026-11-04T10:00:00Z' }),
        });
        return [200, now];
      },
    }),
  );
  openTrace();
  expect(await screen.findByText('Not agreed')).toBeTruthy();
  expect(screen.getByText('2 scores, and people do not agree. Please decide.')).toBeTruthy();
  expect(screen.getByText(/100 of 100/)).toBeTruthy();
  expect(screen.getByText(/this feedback looks unusual/)).toBeTruthy();
  press('It is bad');
  expect(await screen.findByText(/^Local user decided this on/)).toBeTruthy();
  expect(screen.getByText('Bad')).toBeTruthy();
  press('Take the decision back');
  expect(await screen.findByText('Not agreed')).toBeTruthy();
  const sent = calls.filter((it) => it.call.startsWith('PUT')).map((it) => it.body);
  expect(sent).toEqual([{ is_good: false }, { is_good: null }]);
});

it('keeps the first answer beside a better one that a person writes', async () => {
  let now = opinions();
  const calls = play(
    trace({
      [OPINIONS]: () => [200, now],
      'POST /items/trace-1/better-answers': (_, body) => {
        const made = better({ ...(body as object), state: 'accepted' });
        now = opinions({ better_answers: [made] });
        return [200, made];
      },
    }),
  );
  openTrace();
  fireEvent.click(await screen.findByRole('button', { name: 'Write a better answer' }));
  press('Save the answer');
  expect(await screen.findByText('This is still the first answer. Change it.')).toBeTruthy();
  fill('Better answer', 'SAMPLE: The claim form and the bill.');
  press('Save the answer');
  const mine = await screen.findByRole('article', { name: 'Written by Sample Person' });
  expect(within(mine).getByText('SAMPLE: The claim form and the bill.')).toBeTruthy();
  const first = screen.getByRole('region', { name: 'First answer' });
  expect(within(first).getByText('SAMPLE: The claim form.')).toBeTruthy();
  expect(calls.find((it) => it.call.startsWith('POST'))?.body).toEqual({
    text: 'SAMPLE: The claim form and the bill.',
    accept: true,
  });
});

it('asks for a reason before it takes an answer that the judge found worse', async () => {
  const worse = better({
    writer: 'teacher',
    written_by: 'Sample teacher',
    is_worse: true,
    scores: { judge: 'judge-1', first: 8, new: 5.5 },
  });
  const used = better({
    id: 'better-2',
    state: 'accepted',
    dataset_version_id: 'v-1',
    dataset_name: 'Sample dataset',
  });
  const calls = play(
    trace({
      [OPINIONS]: () => [200, opinions({ better_answers: [worse, used] })],
      'PUT /better-answers/better-1/state': () => [200, worse],
    }),
  );
  openTrace();
  expect(await screen.findByText('Worse than the first')).toBeTruthy();
  expect(
    await screen.findByText(
      'The judge Sample judge gave the first answer 8 and this one 5.5, of 10.',
    ),
  ).toBeTruthy();
  // One that is in a dataset can no longer change here.
  const inDataset = screen.getByRole('article', { name: 'Written by Sample Person' });
  expect(within(inDataset).getByRole('link', { name: 'Sample dataset' })).toBeTruthy();
  expect(within(inDataset).queryByRole('button')).toBeNull();
  press('Accept');
  press('Accept it');
  expect(await screen.findByText('Say why it is better.')).toBeTruthy();
  expect(calls.some((it) => it.call.startsWith('PUT'))).toBe(false);
  fill('Why it is better', 'SAMPLE: It names the bill.');
  press('Accept it');
  await waitFor(() =>
    expect(calls.find((it) => it.call.startsWith('PUT'))?.body).toEqual({
      state: 'accepted',
      reason: 'SAMPLE: It names the bill.',
    }),
  );
  press('Reject');
  await waitFor(() =>
    expect(calls.filter((it) => it.call.startsWith('PUT'))[1]?.body).toEqual({
      state: 'rejected',
      reason: null,
    }),
  );
});

it('starts a teacher only after its terms and a person allow it', async () => {
  let allowed = false;
  let isDecided = false;
  const calls = play(
    trace({
      'POST /api/v1/catalogue/check': () => [
        200,
        licence(
          allowed
            ? {}
            : {
                allowed: false,
                reason: 'SAMPLE: No learning from its answers.',
                next_step: 'SAMPLE: Choose another model.',
              },
        ),
      ],
      'POST /rewrites': () =>
        isDecided ? [200, rewrite()] : [409, refusal('registry.gate_open', 'SAMPLE: Ask first.')],
    }),
  );
  openTrace();
  fireEvent.click(await screen.findByRole('button', { name: 'Ask a teacher' }));
  press('Write better answers');
  expect(await screen.findByText('Choose the model that writes the answers.')).toBeTruthy();
  await screen.findAllByRole('option', { name: 'Sample teacher (sample data)' });
  fill('Teacher', 'teacher-1');
  expect(await screen.findByText('This model is locked for this purpose')).toBeTruthy();
  expect(screen.getByText('SAMPLE: No learning from its answers.')).toBeTruthy();
  allowed = true;
  fill('Teacher', 'judge-1');
  expect(await screen.findByText('SAMPLE: These terms allow it.')).toBeTruthy();
  fill('Judge', 'judge-1');
  press('Write better answers');
  expect(await screen.findByText('Choose another model than the teacher.')).toBeTruthy();
  fill('Teacher', 'teacher-1');
  fill(/^What you want from the new answers/, ' SAMPLE: Name the bill. ');
  press('Write better answers');
  expect(await screen.findByText('This model needs a decision first')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Open “Decisions”' })).toBeTruthy();
  isDecided = true;
  press('Write better answers');
  expect(await screen.findByText(`At /traces/rewrites/run-1?project=${PROJECT}`)).toBeTruthy();
  expect(calls.filter((it) => it.call === 'POST /rewrites')[1]?.body).toEqual({
    project_id: PROJECT,
    teacher_id: 'teacher-1',
    judge_id: 'judge-1',
    wishes: 'SAMPLE: Name the bill.',
    trace_ids: ['trace-1'],
  });
});

it('leads from one request of the review to the next', async () => {
  const item = (id: string, at: string) => ({
    trace: summary(id, `SAMPLE: ${id}?`, { at }),
    waiting: 1,
    is_mixed: false,
  });
  play(
    trace({
      'GET /review/items': () => [
        200,
        {
          items: [
            item('newer', '2026-11-02T10:00:00Z'),
            item('trace-1', '2026-11-02T09:00:00Z'),
            item('older', '2026-11-02T08:00:00Z'),
          ],
          next_cursor: null,
        },
      ],
    }),
  );
  openTrace('from=review');
  const next = await screen.findByRole('link', { name: 'Next in the review' });
  expect(next.getAttribute('href')).toBe(`/traces/items/older?project=${PROJECT}&from=review`);
  expect(screen.getByRole('link', { name: 'Review of answers' })).toBeTruthy();
});

const waiting = (more: Record<string, Answer> = {}): Record<string, Answer> => ({
  'GET /review': () => [200, review()],
  'GET /review/items': () => [200, { items: [], next_cursor: null }],
  'GET /rewrites': () => [200, []],
  'GET /api/v1/catalogue/models': () => [200, MODELS],
  ...more,
});

it('says that nothing waits, and opens what does', async () => {
  let items: unknown[] = [];
  play(waiting({ 'GET /review/items': () => [200, { items, next_cursor: null }] }));
  open(ReviewScreen);
  expect(await screen.findByText('Nothing waits for you')).toBeTruthy();
  cleanup();
  items = [
    {
      trace: summary('t1', 'SAMPLE: One?', { opinion: 'mixed' }),
      waiting: 2,
      is_mixed: true,
    },
  ];
  open(ReviewScreen);
  fireEvent.click(await screen.findByText('SAMPLE: One?'));
  expect(
    await screen.findByText(`At /traces/items/t1?project=${PROJECT}&from=review`),
  ).toBeTruthy();
});

it('asks about feedback that looks unusual', async () => {
  const sender = (counts: boolean | null) => ({
    id: 'sender-1',
    is_key: true,
    name: 'Sample key',
    unusual: 'all_the_same',
    unusual_at: '2026-11-04T09:00:00Z',
    scores: 500,
    counts,
    decided_by: counts === null ? null : 'Local user',
    decided_at: counts === null ? null : '2026-11-04T10:00:00Z',
  });
  let now = sender(null);
  const calls = play(
    waiting({
      'GET /review': () => [200, review({ senders: [now] })],
      'PUT /feedback/senders/sender-1': (_, body) => {
        now = sender((body as { counts: boolean }).counts);
        return [200, review({ senders: [now] })];
      },
    }),
  );
  open(ReviewScreen);
  expect(await screen.findByText('Does not count yet')).toBeTruthy();
  expect(screen.getByText(/Nearly all scores that came with this key are the same/)).toBeTruthy();
  press('Count the feedback of Sample key');
  expect(await screen.findByText('Counts')).toBeTruthy();
  expect(screen.getByText(/Local user decided on/)).toBeTruthy();
  expect(calls.find((it) => it.call.startsWith('PUT'))?.body).toEqual({
    project_id: PROJECT,
    counts: true,
  });
});

it('puts accepted answers into a dataset, and says what stayed out', async () => {
  let ready = 3;
  const calls = play(
    waiting({
      'GET /review': () => [200, review({ ready })],
      'GET /api/v1/datasets/versions': () => [
        200,
        {
          items: [
            { id: 'v-1', dataset_name: 'Sample dataset', number: 2, state: 'draft' },
            { id: 'v-0', dataset_name: 'Sample dataset', number: 1, state: 'frozen' },
          ],
          next_cursor: null,
        },
      ],
      'POST /better-answers/to-dataset': () => {
        ready = 1;
        return [
          200,
          {
            version_id: 'v-1',
            dataset_name: 'Sample dataset',
            rows: 2,
            left_out: { for_testing: 1 },
          },
        ];
      },
    }),
  );
  open(ReviewScreen);
  expect(await screen.findByText('3 accepted answers are in no dataset yet')).toBeTruthy();
  press('Put them into a dataset');
  await screen.findByRole('option', { name: 'Sample dataset, version 2' });
  expect(screen.queryByRole('option', { name: 'Sample dataset, version 1' })).toBeNull();
  fill('Name', ' ');
  press('Put them into the dataset');
  expect(await screen.findByText('Give the dataset a name.')).toBeTruthy();
  fill('Dataset', 'v-1');
  fireEvent.click(screen.getByLabelText('To prefer the new answer to the first one'));
  press('Put them into the dataset');
  expect(
    await screen.findByText(
      '2 answers are now in “Sample dataset”. Left out: 1 for testing or kept out.',
    ),
  ).toBeTruthy();
  expect(await screen.findByText('1 accepted answer is in no dataset yet')).toBeTruthy();
  expect(calls.find((it) => it.call.startsWith('POST'))?.body).toEqual({
    project_id: PROJECT,
    kind: 'preference',
    name: null,
    version_id: 'v-1',
    line_id: null,
  });
});

it('names datasets that still have answers of deleted traces', async () => {
  const left = {
    version_id: 'v-1',
    dataset_name: 'Sample dataset',
    number: 1,
    rows: 2,
    last_at: '2026-11-04T09:00:00Z',
  };
  let now = [left];
  const calls = play(
    waiting({
      'GET /review': () => [200, review({ left_in_datasets: now })],
      'POST /review/datasets/v-1/next': () => [200, { version_id: 'v-2', number: 2 }],
      'DELETE /review/datasets/v-1': () => {
        now = [];
        return [200, review()];
      },
    }),
  );
  open(ReviewScreen);
  expect(
    await screen.findByText('“Sample dataset”, version 1, still has 2 rows of deleted traces'),
  ).toBeTruthy();
  press('Make a version without them');
  const next = await screen.findByRole('link', { name: 'Version 2' });
  expect(next.getAttribute('href')).toContain('/datasets/versions/v-2');
  expect(screen.queryByRole('button', { name: 'Make a version without them' })).toBeNull();
  press('I took care of it');
  await waitFor(() => expect(screen.queryByText(/rows of deleted traces/)).toBeNull());
  expect(calls.find((it) => it.call.startsWith('DELETE'))?.query.get('project_id')).toBe(PROJECT);
});

it('shows what a teacher does, and stops it', async () => {
  let now = rewrite({ state: 'running', done: 1, done_at: null, outcomes: { written: 1 } });
  const calls = play({
    'GET /rewrites/run-1': () => [200, now],
    'GET /api/v1/catalogue/models': () => [200, MODELS],
    'POST /rewrites/run-1/stop': () => {
      now = rewrite({
        state: 'cancelled',
        problem: 'SAMPLE: Somebody stopped it.',
        next_step: 'SAMPLE: Start it again.',
      });
      return [200, now];
    },
  });
  open(RewriteScreen, { params: { rewriteId: 'run-1' } });
  expect(
    await screen.findByRole('heading', { name: 'Better answers by Sample teacher' }),
  ).toBeTruthy();
  expect(screen.getByText('1 of 4')).toBeTruthy();
  press('Stop');
  expect(await screen.findByText('SAMPLE: Somebody stopped it.')).toBeTruthy();
  expect(
    screen.getByText('3 new answers. The judge found 1 worse than the first ones.'),
  ).toBeTruthy();
  expect(screen.getByText('The conversation is for testing, or kept out')).toBeTruthy();
  expect(screen.getByText('$0.12')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Look at the new answers' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
  expect(calls.filter((it) => it.call.startsWith('POST'))).toHaveLength(1);
});
