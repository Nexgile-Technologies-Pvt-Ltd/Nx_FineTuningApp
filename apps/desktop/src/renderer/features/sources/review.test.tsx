import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useSearchParams } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ReviewScreen } from './ReviewScreen';
import { list, play } from './testing';

const PROJECT = '01900000-0000-7000-8000-0000000000aa';
const AS_OF = '2026-03-02T08:00:00Z';

const queue = {
  waiting: 3,
  ready: 5,
  reading: 0,
  groups: [
    { code: 'low_confidence', title: 'Read with low confidence', count: 2, can_accept: true },
    { code: 'damaged', title: 'Damaged', count: 1, can_accept: false },
  ],
  limit: 0.8,
  lines: ['Claims letters'],
  as_of: AS_OF,
};

const document = (id: string, more = {}) => ({
  id,
  project_id: PROJECT,
  source_id: 'source-1',
  source_name: 'Sample share',
  path: `Claims/${id}.pdf`,
  name: `${id}.pdf`,
  folder: 'Claims',
  state: 'needs_review',
  state_reason: 'The text was read with a confidence of 0.62.',
  page_count: 1,
  ...more,
});

function Frame() {
  const [query] = useSearchParams();
  const { pathname, search } = useLocation();
  return (
    <>
      <ReviewScreen params={{}} query={query} projectId={PROJECT} />
      <output data-testid="address">{pathname + search}</output>
    </>
  );
}

function open(answers: Parameters<typeof play>[0] = {}) {
  const engine = play({
    'GET /review': () => [200, queue],
    'GET /review/documents': () => [
      200,
      list(document('one'), document('two'), document('three', { page_count: null })),
    ],
    'GET /connections': () => [200, list()],
    'GET /languages': () => [200, [{ code: 'en', name: 'English' }]],
    ...answers,
  });
  render(
    <MemoryRouter initialEntries={[`/sources/review?project=${PROJECT}`]}>
      <Routes>
        <Route path="*" element={<Frame />} />
      </Routes>
    </MemoryRouter>,
  );
  return engine;
}

beforeEach(() => {
  // jsdom has no dialogs yet.
  HTMLDialogElement.prototype.showModal ??= function show(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
  // The table draws only the rows that fit.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.nx = undefined;
});

const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));

it('says how many wait, and what goes on without them', async () => {
  open();
  await screen.findByText('3 documents wait for you');
  expect(screen.getByText(/1 model line goes on without them: Claims letters\./)).toBeTruthy();
  expect(screen.getByText(/confidence below 80%/)).toBeTruthy();
  // A file without text cannot be accepted.
  expect(screen.queryByRole('button', { name: /^Accept: 1 document in/ })).toBeNull();
});

it('accepts a whole group, as it was when the person looked', async () => {
  let waits = 3;
  const { calls } = open({
    'GET /review': () => [200, { ...queue, waiting: waits }],
    'POST /review/decisions': () => {
      waits = 1;
      return [200, { done: 1, not_done: 1, job_id: null }];
    },
  });
  await screen.findByText('3 documents wait for you');
  press('Accept: 2 documents in “Read with low confidence”');
  press('Accept 2 documents');
  await screen.findByText(
    '1 document accepted. 1 document still waits, because it changed or has no text.',
  );
  expect(calls.find(({ call }) => call.startsWith('POST'))?.body).toEqual({
    project_id: PROJECT,
    as_of: AS_OF,
    code: 'low_confidence',
    document_ids: [],
    kind: 'accept',
    reason: '',
  });
  await screen.findByText('1 document waits for you');
});

it('decides about the documents that were chosen', async () => {
  const { calls } = open({
    'POST /review/decisions': () => [200, { done: 2, not_done: 0, job_id: null }],
  });
  const table = await screen.findByRole('grid', { name: 'Documents that wait' });
  const choose = async (name: string) => {
    const row = (await within(table).findByText(name)).closest('[role=row]') as HTMLElement;
    fireEvent.click(within(row).getByRole('checkbox'));
  };
  await choose('one.pdf');
  expect(screen.getByRole('button', { name: /^Accept: 1 document that/ })).toBeTruthy();
  await choose('three.pdf');
  expect(screen.queryByRole('button', { name: /^Accept: 2 documents that/ })).toBeNull();
  press('Leave out: 2 documents that you chose');
  const reason = screen.getByRole('textbox', { name: 'Reason' });
  fireEvent.change(reason, { target: { value: 'Too old.' } });
  press('Leave 2 documents out');
  await screen.findByText('2 documents left out.');
  expect(calls.find(({ call }) => call.startsWith('POST'))?.body).toMatchObject({
    document_ids: ['one', 'three'],
    kind: 'exclude',
    reason: 'Too old.',
  });
});

it('opens a document so that the next one of its group comes after it', async () => {
  open();
  const choice = await screen.findByLabelText('Why they wait');
  fireEvent.change(choice, { target: { value: 'low_confidence' } });
  fireEvent.click(await screen.findByText('two.pdf'));
  expect(screen.getByTestId('address').textContent).toBe(
    `/sources/documents/two?project=${PROJECT}&queue=low_confidence`,
  );
});

it('refuses a limit that is not a share, and says what changed', async () => {
  const { calls } = open({
    'PUT /review/limit': () => [200, { ...queue, waiting: 1, limit: 0.625 }],
  });
  await screen.findByText('3 documents wait for you');
  press('Change the limit');
  const field = screen.getByRole('textbox', { name: /when its confidence is below/ });
  expect((field as HTMLInputElement).value).toBe('80');
  fireEvent.change(field, { target: { value: '120' } });
  press('Save the limit');
  expect(screen.getByText('Write a number from 0 to 100.')).toBeTruthy();
  fireEvent.change(field, { target: { value: '62.5' } });
  press('Save the limit');
  await screen.findByText('The limit is 62.5% now. 1 document waits.');
  expect(calls.find(({ call }) => call.startsWith('PUT'))?.body).toEqual({
    project_id: PROJECT,
    limit: 0.625,
  });
});

it('says when nothing waits, and when there is nothing yet', async () => {
  const none = { ...queue, waiting: 0, groups: [] };
  open({ 'GET /review': () => [200, none] });
  await screen.findByText('No document waits for you');
  cleanup();
  open({ 'GET /review': () => [200, { ...none, ready: 0 }] });
  await screen.findByText('No documents yet');
});

it('says why the queue cannot be loaded', async () => {
  const problem = {
    code: 'made_up',
    status: 503,
    title: 'No answer',
    detail: 'The database is busy.',
    next_step: 'Try again.',
  };
  open({ 'GET /review': () => [503, problem] });
  await screen.findByText(/The database is busy/);
});
