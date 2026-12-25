import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, expect, it } from 'vitest';
import type { ScreenProps } from '../../app/feature';
import { type MyRights, RightsProvider } from '../../app/rights';
import { DoubtsScreen } from './DoubtsScreen';
import { ThemeScreen } from './ThemeScreen';
import { ThemesScreen } from './ThemesScreen';
import { TraceScreen } from './TraceScreen';
import {
  type Answer,
  agent,
  agents,
  details,
  filter,
  licence,
  MODELS,
  NO_CHOICES,
  oneCase,
  opinions,
  PROJECT,
  play,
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
      <MemoryRouter initialEntries={[`/here?${query}`]}>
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

const failure = (id: string, question: string, more: object = {}) => ({
  ...summary(id, question),
  reasons: ['rated_bad'],
  grader: null,
  doubt: null,
  ...more,
});

const theme = (more: object = {}) => ({
  id: 'theme-1',
  project_id: PROJECT,
  grouping_id: 'group-1',
  parent_id: null,
  kind: 'meaning',
  name: 'parcel, late',
  is_renamed: false,
  error_code: null,
  size: 41,
  size_at_first: 41,
  examples: [failure('trace-1', 'SAMPLE: Where is my parcel?')],
  to_doubt: 0,
  plan: null,
  note: null,
  planned_by: null,
  planned_at: null,
  follow_up: null,
  can_split: true,
  is_split: false,
  parts: [],
  ...more,
});

const other = theme({
  id: 'theme-9',
  kind: 'other',
  name: 'Other',
  size: 4,
  size_at_first: 4,
  examples: [],
  can_split: false,
});

const grouping = (more: object = {}) => ({
  id: 'group-1',
  project_id: PROJECT,
  filter: filter(),
  state: 'done',
  problem: null,
  next_step: null,
  done: 45,
  total: 45,
  failures: 45,
  model: 'sample-embedding@1',
  job_id: 'job-1',
  made_by: 'Sample Person',
  made_at: '2026-11-04T09:00:00Z',
  done_at: '2026-11-04T09:01:00Z',
  ...more,
});

const followUp = (more: object = {}) => ({
  state: 'done',
  problem: null,
  next_step: null,
  done: 0,
  total: 0,
  job_id: 'job-2',
  made_by: 'Sample Person',
  made_at: '2026-11-08T09:00:00Z',
  counted_at: '2026-11-08T09:00:05Z',
  requests: 120,
  ...more,
});

const overview = (total: number) => ({
  total,
  by_reason: { rated_bad: total, graded_bad: 0, cut_off: 0, no_answer: 0 },
  least: 30,
  most: 5000,
});

const page = (...items: object[]) => ({ items, next_cursor: null });

const around = (more: Record<string, Answer> = {}): Record<string, Answer> => ({
  'GET /agents': () => [200, agents(agent())],
  'GET /choices': () => [200, NO_CHOICES],
  'GET /failures/overview': () => [200, overview(45)],
  'GET /failures': () => [200, page(failure('trace-1', 'SAMPLE: Where is my parcel?'))],
  'GET /groupings': () => [200, [grouping()]],
  'GET /groupings/group-1': () => [
    200,
    { grouping: grouping(), follow_up: null, themes: [theme(), other] },
  ],
  'GET /themes/theme-1': () => [200, theme()],
  'GET /themes/theme-1/cases': () => [200, page(failure('trace-1', 'SAMPLE: Where is it?'))],
  'GET /api/v1/catalogue/models': () => [200, MODELS],
  'POST /api/v1/catalogue/check': () => [200, licence()],
  ...more,
});

const openTheme = () => open(ThemeScreen, { params: { themeId: 'theme-1' } });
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

it('shows only the list when there are too few failures', async () => {
  play(
    around({
      'GET /groupings': () => [200, []],
      'GET /failures/overview': () => [200, overview(12)],
    }),
  );
  open(ThemesScreen);
  expect(
    await screen.findByText('Themes need at least 30 failures, and there are 12'),
  ).toBeTruthy();
  expect(await screen.findByText('SAMPLE: Where is my parcel?')).toBeTruthy();
  expect(screen.getByText('People rated it bad')).toBeTruthy();
  expect(screen.queryByRole('tab')).toBeNull();
  expect(screen.queryByRole('button', { name: /into themes/ })).toBeNull();
});

it('groups the failures, and shows how far it is', async () => {
  let state = 'none';
  const calls = play(
    around({
      'GET /groupings': () => [200, state === 'none' ? [] : [grouping({ state })]],
      'POST /groupings': () => {
        state = 'running';
        return [200, grouping({ state, done: 0 })];
      },
      'GET /groupings/group-1': () => [
        200,
        {
          grouping: grouping({ state, done: 20 }),
          follow_up: null,
          themes: state === 'done' ? [theme(), other] : [],
        },
      ],
    }),
  );
  open(ThemesScreen);
  expect(await screen.findByText('45 failures in no theme yet')).toBeTruthy();
  press('Group them into themes');
  expect(await screen.findByText('20 of 45')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy();
  state = 'done';
  const found = await screen.findByRole('article', { name: 'Parcel, late' }, { timeout: 3000 });
  expect(within(found).getByText('SAMPLE: Where is my parcel?')).toBeTruthy();
  expect(within(found).getByText(/^41 cases, 91%\./)).toBeTruthy();
  expect(within(found).getByText('Not decided')).toBeTruthy();
  const rest = screen.getByRole('article', { name: 'Other' });
  expect(within(rest).getByText(/^4 cases, 9%\. They fit nowhere\./)).toBeTruthy();
  expect(calls.find((it) => it.call === 'POST /groupings')?.body).toEqual({
    project_id: PROJECT,
    filter: {},
  });
});

it('says what to do when the questions cannot be compared', async () => {
  const broken = grouping({
    state: 'failed',
    problem: 'SAMPLE: No embedding model is here.',
    next_step: 'SAMPLE: Download one.',
  });
  play(
    around({
      'GET /groupings': () => [200, [broken]],
      'GET /groupings/group-1': () => [200, { grouping: broken, follow_up: null, themes: [] }],
    }),
  );
  open(ThemesScreen);
  expect(await screen.findByText('SAMPLE: No embedding model is here.')).toBeTruthy();
  expect(screen.getByText(/SAMPLE: Download one\./)).toBeTruthy();
  fireEvent.click(screen.getByRole('tab', { name: /All failures/ }));
  expect(await screen.findByText('SAMPLE: Where is my parcel?')).toBeTruthy();
});

it('compares the themes with what came since then', async () => {
  let counted = false;
  const later = {
    cases: 41,
    out_of: 300,
    later: [
      {
        version_id: 'v-2',
        name: 'Claims, v2',
        is_new: true,
        cases: 2,
        out_of: 280,
        trend: 'smaller',
      },
      {
        version_id: 'v-1',
        name: 'Claims, v1',
        is_new: false,
        cases: 1,
        out_of: 5,
        trend: 'too_few',
      },
    ],
  };
  play(
    around({
      'GET /groupings/group-1': () => [
        200,
        {
          grouping: grouping(),
          follow_up: counted ? followUp() : null,
          themes: [theme(counted ? { follow_up: later } : {}), other],
        },
      ],
      'POST /groupings/group-1/follow-up': () => {
        counted = true;
        return [200, followUp()];
      },
      'GET /themes/theme-1': () => [200, theme({ follow_up: later })],
    }),
  );
  open(ThemesScreen);
  fireEvent.click(await screen.findByRole('button', { name: 'Count since then' }));
  expect(await screen.findByText('Smaller')).toBeTruthy();
  expect(screen.getByText('Claims, v2')).toBeTruthy();
  expect(screen.queryByText('Claims, v1')).toBeNull();
  expect(screen.getByText(/^Compared with 120 requests that came since then/)).toBeTruthy();
  cleanup();
  openTheme();
  const row = (await screen.findByText('Claims, v2 (new)')).closest('tr') as HTMLElement;
  expect(within(row).getByText('< 1%')).toBeTruthy();
  expect(screen.getByText('Too few answers')).toBeTruthy();
});

it('opens all cases of a theme, and keeps the choice of the owner', async () => {
  let now = theme();
  const calls = play(
    around({
      'GET /themes/theme-1': () => [200, now],
      'PUT /themes/theme-1/plan': (_, body) => {
        now = theme({
          ...(body as object),
          planned_by: 'Local user',
          planned_at: '2026-11-05T09:00:00Z',
        });
        return [200, now];
      },
      'PUT /themes/theme-1/name': (_, body) => {
        now = theme({ ...now, ...(body as object), is_renamed: true });
        return [200, now];
      },
      'POST /rewrites': () => [200, rewrite()],
    }),
  );
  openTheme();
  expect(await screen.findByRole('grid', { name: 'All 41 cases' })).toBeTruthy();
  expect(await screen.findByText('SAMPLE: Where is it?')).toBeTruthy();
  press('Save');
  expect(await screen.findByText('Choose what to do.')).toBeTruthy();
  fireEvent.click(screen.getByRole('radio', { name: /^Better training data/ }));
  fill(/^Note/, 'SAMPLE: Name the day.');
  press('Save');
  expect(await screen.findByText('Next: better answers')).toBeTruthy();
  expect(screen.getByText(/^Local user chose this on/)).toBeTruthy();
  press('Rename');
  fill(/^Name/, 'SAMPLE: Late parcels');
  press('Save the name');
  expect(await screen.findByRole('heading', { name: 'SAMPLE: Late parcels' })).toBeTruthy();
  press('Ask a teacher');
  await screen.findAllByRole('option', { name: 'Sample teacher (sample data)' });
  fill('Teacher', 'teacher-1');
  press('Write better answers');
  expect(await screen.findByText(`At /traces/rewrites/run-1?project=${PROJECT}`)).toBeTruthy();
  expect(calls.find((it) => it.call.endsWith('/plan'))?.body).toEqual({
    plan: 'data',
    note: 'SAMPLE: Name the day.',
  });
  expect(calls.find((it) => it.call === 'POST /rewrites')?.body).toMatchObject({
    theme_id: 'theme-1',
  });
});

it('splits a large theme, and puts it together again', async () => {
  const parts = [
    theme({ id: 'part-1', parent_id: 'theme-1', name: 'SAMPLE: abroad', size: 25 }),
    { ...other, id: 'part-9', parent_id: 'theme-1', size: 16 },
  ];
  const split = theme({ is_split: true, can_split: false, parts });
  let now = theme();
  let isClear = false;
  play(
    around({
      'GET /themes/theme-1': () => [200, now],
      'POST /themes/theme-1/parts': () => {
        if (!isClear) return [409, refusal('traces.theme_not_split', 'SAMPLE: No clear parts.')];
        now = split;
        return [200, now];
      },
      'DELETE /themes/theme-1/parts': () => {
        now = theme();
        return [200, now];
      },
    }),
  );
  openTheme();
  fireEvent.click(await screen.findByRole('button', { name: 'Split it' }));
  expect(await screen.findByText('SAMPLE: No clear parts.')).toBeTruthy();
  isClear = true;
  press('Split it');
  expect(await screen.findByRole('article', { name: 'SAMPLE: abroad' })).toBeTruthy();
  expect(screen.getByRole('article', { name: 'The rest of this theme' })).toBeTruthy();
  press('Put the parts together');
  await waitFor(() => expect(screen.queryByRole('article')).toBeNull());
});

it('sends a wrong grade to the people who write the tests', async () => {
  const grade = {
    grader: 'Sample judge',
    is_good: false,
    at: '2026-11-04T09:00:00Z',
    doubt: null as string | null,
    note: null as string | null,
    doubted_by: null as string | null,
    answered_by: null,
  };
  let now = opinions({ grade });
  const calls = play(
    around({
      'GET /themes/theme-1': () => [200, theme({ to_doubt: 3 })],
      'POST /grader-doubts': () => {
        now = opinions({
          grade: { ...grade, doubt: 'waiting', note: 'SAMPLE: It is right.', doubted_by: 'Me' },
        });
        return [200, { sent: 3 }];
      },
      'GET /items/trace-1': () => [200, details()],
      'GET /cases/case-of-trace-1': () => [200, oneCase()],
      'GET /items/trace-1/opinions': () => [200, now],
    }),
  );
  openTheme();
  fireEvent.click(await screen.findByRole('button', { name: 'The grader is wrong' }));
  fill(/^Why the grader is wrong/, ' SAMPLE: It is right. ');
  press('Send it');
  await waitFor(() =>
    expect(calls.find((it) => it.call === 'POST /grader-doubts')?.body).toEqual({
      project_id: PROJECT,
      note: 'SAMPLE: It is right.',
      theme_id: 'theme-1',
    }),
  );
  cleanup();
  open(TraceScreen, { params: { traceId: 'trace-1' } });
  expect(await screen.findByText(/Me thinks that the grader is wrong\./)).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'The grader is wrong' })).toBeNull();
});

it('lets the people who write the tests decide about a grader', async () => {
  const doubted = {
    ...failure('trace-1', 'SAMPLE: Which form?', { grader: 'Sample judge', doubt: 'waiting' }),
    note: 'SAMPLE: It is right.',
    doubted_by: 'Sample Person',
    doubted_at: '2026-11-04T09:00:00Z',
    answered_by: null,
    answered_at: null,
  };
  const numbers = { grader: 'judge-1', name: 'Sample judge', graded: 40, bad: 9, right: 0 };
  let isDecided = false;
  const answers: Record<string, Answer> = {
    'GET /grader-doubts': () => [200, page(...(isDecided ? [] : [doubted]))],
    'GET /grader-doubts/graders': () => [
      200,
      [{ ...numbers, waiting: isDecided ? 0 : 1, wrong: isDecided ? 1 : 0 }],
    ],
    'POST /grader-doubts/decisions': () => {
      isDecided = true;
      return [200, []];
    },
  };
  play(answers);
  const reader = { everywhere: [], projects: [{ project_id: PROJECT, rights: ['look'] }] };
  open(DoubtsScreen, { mine: reader as unknown as MyRights });
  expect(await screen.findByText('You can read this, and not decide')).toBeTruthy();
  expect(await screen.findByText('SAMPLE: It is right.')).toBeTruthy();
  expect(screen.queryByRole('checkbox')).toBeNull();
  cleanup();

  const calls = play(answers);
  open(DoubtsScreen);
  await screen.findByText('SAMPLE: It is right.');
  const row = screen.getAllByRole('checkbox').at(-1) as HTMLElement;
  fireEvent.click(row);
  press('The grader is wrong');
  expect(await screen.findByText('No doubt waits')).toBeTruthy();
  expect(screen.getByText(/^1 answer was graded wrongly\./)).toBeTruthy();
  expect(calls.find((it) => it.call.startsWith('POST'))?.body).toEqual({
    project_id: PROJECT,
    trace_ids: ['trace-1'],
    is_wrong: true,
  });
});
