/** The charts for a release decision, with made-up results that the real rules have judged. */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import RELEASE from '../../../../../../fixtures/charts/release.json';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import { Cases, ChangesChart, SliceChart } from './RunCharts';
import { RunScreen } from './RunScreen';
import type { RunInfo, RunReport } from './run-words';
import { optionsOf, sameCases, TradeOffs } from './TradeOffs';

const report = RELEASE.report as unknown as RunReport;
const runs = RELEASE.runs as unknown as RunInfo[];
const { gate } = RELEASE.gate;
const RUN = report.run.id;

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  // jsdom has no dialogs.
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

type Answers = Record<string, (request: EngineRequest) => unknown>;

function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async (sent) => {
    const [path = ''] = sent.path.replace('/api/v1/evaluation', '').split('?');
    const body = answers[path]?.(sent);
    return {
      status: body === undefined ? 404 : 200,
      contentType: 'application/json',
      body: JSON.stringify(body ?? {}),
    };
  });
  window.nx = { request } as unknown as NonNullable<typeof window.nx>;
  return request;
}

function show(element: React.ReactNode, address = '/') {
  const router = createMemoryRouter(
    [
      { path: '/', element },
      { path: '*', element: <p>Another page</p> },
    ],
    { initialEntries: [address] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

const withRun = (change: object): RunReport => ({ ...report, run: { ...report.run, ...change } });

const casePage = (items: object[], hidden = 0) => ({
  items,
  next_cursor: null,
  total: items.length,
  hidden_blind_cases: hidden,
  deleted_cases: 0,
});
const entry = (id: string, subject: string, live: string) => ({
  case_id: id,
  question: `Sample question ${id}`,
  slice: 'Appeals',
  importance: 'normal',
  critical: false,
  results: { subject, live },
  disagree: false,
});

it('shows the result of the gate itself for the run that decides', async () => {
  const request = playEngine({
    [`/versions/${gate.version_id}/gate`]: () => RELEASE.gate,
  });
  show(<SliceChart report={report} />);
  expect(await screen.findByText(gate.summary)).toBeTruthy();
  expect(request.mock.calls.map(([sent]) => sent.path)).toEqual([
    `/api/v1/evaluation/versions/${gate.version_id}/gate`,
  ]);
  expect(screen.queryByText(/It is not the run that decides/)).toBeNull();
});

it('uses the same rules for a run that does not decide, and says so', async () => {
  playEngine({
    [`/versions/${gate.version_id}/gate`]: () => ({
      ...RELEASE.gate,
      gate: { ...gate, run_id: 'another', summary: 'The other run passed.' },
    }),
    [`/runs/${RUN}/assessment`]: () => ({
      assessment: { ...gate, summary: 'Not ready with this run.' },
      currency: null,
    }),
  });
  show(<SliceChart report={report} />);
  expect(await screen.findByText('Not ready with this run.')).toBeTruthy();
  expect(screen.getByText(/It is not the run that decides/)).toBeTruthy();
  expect(screen.queryByText('The other run passed.')).toBeNull();
});

it('finds one of 200 categories', async () => {
  playEngine({ [`/versions/${gate.version_id}/gate`]: () => RELEASE.gate });
  const [first] = report.run.slices ?? [];
  const slices = Array.from({ length: 200 }, (_, at) => ({ ...first, name: `Category ${at}` }));
  show(<SliceChart report={withRun({ slices })} />);
  const search = await screen.findByRole('searchbox', { name: 'Find a category' });
  expect(screen.getByText(/15 of 200 categories, the weakest first/)).toBeTruthy();
  fireEvent.change(search, { target: { value: 'category 17' } });
  expect(await screen.findByText(/11 of 200 categories/)).toBeTruthy();
  fireEvent.change(search, { target: { value: 'nothing' } });
  expect(await screen.findByText('No category with this name')).toBeTruthy();
  fireEvent.change(search, { target: { value: '' } });
  fireEvent.click(screen.getByRole('button', { name: 'Show all 200 categories' }));
  await waitFor(() => expect(screen.queryByText(/of 200 categories/)).toBeNull());
});

it('keeps the search in the address, so that "Back" finds the same chart', async () => {
  playEngine({ [`/versions/${gate.version_id}/gate`]: () => RELEASE.gate });
  const [first] = report.run.slices ?? [];
  const slices = Array.from({ length: 20 }, (_, at) => ({ ...first, name: `Category ${at}` }));
  const chart = <SliceChart report={withRun({ slices })} />;
  const router = show(chart);
  const search = await screen.findByRole('searchbox', { name: 'Find a category' });
  fireEvent.change(search, { target: { value: 'category 1' } });
  await waitFor(() => expect(router.state.location.search).toBe('?category=category+1'));
  cleanup();
  show(chart, `/${router.state.location.search}`);
  expect(await screen.findByText(/11 of 20 categories/)).toBeTruthy();
  expect(screen.getByRole<HTMLInputElement>('searchbox', { name: 'Find a category' }).value).toBe(
    'category 1',
  );
});

it('leads from a category to a case, and back to the categories', async () => {
  playEngine({ [`/runs/${RUN}/cases`]: () => casePage([entry('c1', 'failed', 'passed')], 1) });
  const router = show(
    <Cases run={report.run} slice="Appeals" view="all" order="result" expected={1} tab="slices" />,
    '/?tab=slices&category=app',
  );
  fireEvent.click(await screen.findByText('Sample question c1'));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(`/evaluation/runs/${RUN}/cases/c1`),
  );
  expect(router.state.location.search).toBe('?tab=slices&category=app');
});

it('leads from a broken case to its page, and counts the blind ones', async () => {
  const request = playEngine({
    [`/runs/${RUN}/cases`]: () =>
      casePage([entry('c1', 'failed', 'passed'), entry('c2', 'failed', 'passed')], 37),
  });
  const router = show(
    <Cases
      run={report.run}
      slice="Appeals"
      view="worse_than_live"
      order="importance"
      expected={6}
    />,
  );
  expect(await screen.findByText('Sample question c1')).toBeTruthy();
  expect(request.mock.calls[0]?.[0].path).toContain('view=worse_than_live&slice=Appeals');
  expect(screen.getByText(/4 of these 6 cases are blind/)).toBeTruthy();
  fireEvent.click(screen.getByText('Sample question c1'));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(`/evaluation/runs/${RUN}/cases/c1`),
  );
  expect(router.state.location.search).toContain('view=worse_than_live');
});

it('leaves the changed cases out of the unchanged ones', async () => {
  playEngine({
    [`/runs/${RUN}/cases`]: () =>
      casePage([
        entry('c1', 'failed', 'passed'),
        entry('c2', 'passed', 'passed'),
        entry('c3', 'error', 'failed'),
      ]),
  });
  show(
    <Cases run={report.run} slice="Appeals" view="same_as_live" order="importance" expected={2} />,
  );
  expect(await screen.findByText('Sample question c2')).toBeTruthy();
  expect(screen.getByText('Sample question c3')).toBeTruthy();
  expect(screen.queryByText('Sample question c1')).toBeNull();
});

it('says why there is no comparison', () => {
  const live = {
    reference: 'live',
    available: false,
    unavailable_reason: 'There is no live version yet.',
  };
  show(<ChangesChart report={withRun({ against_live: live })} />);
  expect(screen.getByText('There is no live version yet.')).toBeTruthy();
  expect(screen.queryByRole('listbox')).toBeNull();
});

it('refuses a comparison on other cases', () => {
  const { against_live: live } = RELEASE.report.run;
  const comparison = {
    ...live.comparison,
    difference: 'not_comparable',
    detail: 'The two were tested on different cases.',
  };
  show(<ChangesChart report={withRun({ against_live: { ...live, comparison } })} />);
  expect(screen.getByText('The two were tested on different cases.')).toBeTruthy();
  expect(screen.queryByRole('listbox')).toBeNull();
});

it('compares only models that answered the same cases', async () => {
  const [group, other] = sameCases(runs);
  expect(group?.name).toBe('Claims questions, version 3, with the blind part');
  expect(other?.name).toBe('Claims questions, version 2, with the blind part');
  playEngine({ '/runs': () => ({ items: runs, next_cursor: null }) });
  show(<TradeOffs lineId="line" />);
  // Once against the cost and once against the time.
  expect(await screen.findAllByText(/^The best trade-offs are “Sample Small 3B”/)).toHaveLength(2);
  expect(screen.getByText(/^Claims triage, version 2: Claims questions, version 2/)).toBeTruthy();
  expect(
    screen.getByText('“Sample Local 7B” is not in the chart, because its cost was not measured.'),
  ).toBeTruthy();
});

it('takes the newest run of each model, and a reference only when it has no run', () => {
  const [newest] = runs;
  if (!newest) throw new Error('There is no run.');
  const old = { ...newest, run: { ...newest.run, id: 'old', created_at: '2026-11-01T09:00:00Z' } };
  const [group] = sameCases([...runs, old]);
  if (!group) throw new Error('There is no group.');
  const options = optionsOf(group);
  expect(options.map((it) => [it.name, it.isReference])).toEqual([
    ['Claims triage, version 4', false],
    ['Claims triage, version 3', false],
    ['Sample Small 3B', false],
    ['Sample Medium 14B', false],
    ['Sample Local 7B', false],
    ['Sample Frontier 1', true],
  ]);
  expect(options[0]?.id).toBe(newest.run.id);
});

it('shows nothing before two models have a result', async () => {
  const request = playEngine({ '/runs': () => ({ items: [], next_cursor: null }) });
  show(<TradeOffs lineId="line" />);
  await waitFor(() => expect(request).toHaveBeenCalled());
  await waitFor(() => expect(screen.queryByText('Loading the results')).toBeNull());
  expect(screen.queryByRole('region')).toBeNull();
});

it('offers its charts for the evidence pack of the tested version, and of no other model', async () => {
  for (const [versionId, blocked] of [
    [gate.version_id, null],
    [null, 'true'],
  ] as const) {
    const subject = { ...report.run.subject, version_id: versionId };
    playEngine({
      [`/runs/${RUN}`]: () => ({ ...withRun({ subject }), grader_names: {} }),
      [`/versions/${gate.version_id}/gate`]: () => RELEASE.gate,
      [`/runs/${RUN}/assessment`]: () => ({ assessment: gate, currency: null }),
    });
    show(<RunScreen params={{ id: RUN }} query={new URLSearchParams()} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Export' }));
    const attach = await screen.findByRole('menuitem', { name: /Attach to evidence pack/ });
    expect(attach.getAttribute('aria-disabled')).toBe(blocked);
    cleanup();
  }
});
