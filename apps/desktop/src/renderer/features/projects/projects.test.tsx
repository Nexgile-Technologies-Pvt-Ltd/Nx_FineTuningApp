/** The project screens inside the real frame, with a made-up engine. The full way is in e2e/projects.browser.ts. */
import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { NxBridge } from '../../../preload/contract';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import { App } from '../../app/App';
import type { MyRights } from '../../app/rights';
import type { StageView } from './stages';
import type { Line, Project } from './words';

type Loss = Schemas['LossView'];
type Run = Schemas['LineRunView'];
type Entry = Schemas['RunEntryView'];

const project = (id: string, name: string, archived_at: string | null = null): Project => ({
  id,
  name,
  business_unit: 'Sample: Insurance',
  owner_name: 'Dana (made up)',
  cost_centre: null,
  budget: null,
  data_folder: null,
  is_sample: false,
  created_at: '2026-12-25T09:00:00Z',
  updated_at: '2026-12-25T09:00:00Z',
  archived_at,
});

const line = (id: string, project_id: string, name: string): Line => ({
  id,
  project_id,
  name,
  task_description: 'Sort claims by urgency.',
  owner_name: 'Dana (made up)',
  stage: 'train',
  created_at: '2026-12-25T09:00:00Z',
  updated_at: '2026-12-25T09:00:00Z',
  archived_at: null,
  read_only_reason: null,
});

const stage = (more: Partial<StageView>): StageView => ({
  stage: 'train',
  number: 4,
  title: 'Train',
  state: 'not_started',
  reported_state: 'not_started',
  reason: 'Nothing has been trained yet.',
  next_step: 'Start a training run.',
  screen_path: '/training?project=p1&line=l1',
  changed_at: null,
  active_runs: [],
  ...more,
});

const run = (more: Partial<Run>): Run => ({
  id: 'r1',
  stage: 'train',
  summary: 'Trained Sample 7B',
  trigger: { kind: 'user', name: 'Dana (made up)' },
  outcome: 'succeeded',
  job_id: 'j1',
  result_path: '/registry?version=v1',
  reason: null,
  started_at: '2026-12-25T09:00:00Z',
  ended_at: '2026-12-25T09:01:35Z',
  ...more,
});

let projects: Project[];
let stages: StageView[];
let runs: Run[];
let entries: Entry[];
let lines: Line[];
let loss: Loss;
/** Null: the engine does not say it, as in most of these tests. */
let rights: MyRights | null;

/** Answers like the engine, from the three lists above. */
function answer({ method, path, body }: EngineRequest): unknown {
  const url = new URL(path, 'http://engine');
  const parts = url.pathname.split('/').slice(3);
  if (parts[0] === 'core') {
    return {
      modules: [{ name: 'projects', title: 'Projects', source: 'real' }],
      sample_data_from: [],
    };
  }
  if (parts[0] === 'security') return rights;
  if (parts[1] === 'lines') {
    const found = lines.find((one) => one.id === parts[2]);
    if (parts[3] === 'pipeline') return { line_id: parts[2], reached: 'train', stages };
    if (parts[5] === 'entries') return entries;
    if (parts[3] === 'runs') return { items: runs, next_cursor: null };
    return parts[3] === 'loss' ? loss : found;
  }
  if (parts[2] === 'lines') {
    return { items: lines.filter((one) => one.project_id === parts[1]), next_cursor: null };
  }
  if (parts[2] === 'guide') return { guide: null };
  if (parts[1]) return projects.find((one) => one.id === parts[1]);
  if (method === 'POST') {
    const made = { ...project('new', ''), ...JSON.parse(body ?? '{}') };
    projects.push(made);
    return made;
  }
  // One on each page, to see that every page is read.
  const at = Number(url.searchParams.get('cursor') ?? 0);
  return {
    items: projects.slice(at, at + 1),
    next_cursor: at + 1 < projects.length ? String(at + 1) : null,
  };
}

const request = vi.fn<Bridge['request']>(async (asked) => {
  const found = answer(asked);
  const missing = { code: 'projects.line_not_found', detail: 'It is not there.', next_step: 'Go.' };
  return {
    status: found ? 200 : 404,
    contentType: 'application/json',
    body: JSON.stringify(found ?? missing),
  };
});

beforeAll(() => {
  // jsdom has no `showModal`.
  HTMLDialogElement.prototype.showModal = function show() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
  window.scrollTo = () => undefined;
});

beforeEach(() => {
  localStorage.clear();
  request.mockClear();
  window.nx = { request };
  projects = [project('p1', 'Sample: Claims'), project('p2', 'Sample: Service')];
  lines = [line('l1', 'p1', 'Claims triage'), line('l2', 'p2', 'Answer letters')];
  loss = { blockers: [], deleted: [], kept: [] };
  rights = null;
  stages = [stage({})];
  runs = [run({})];
  entries = [];
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

function open(address: string) {
  window.location.hash = `#${address}`;
  render(<App />);
}

const chosen = () =>
  screen.getByRole<HTMLSelectElement>('combobox', { name: 'Project' }).selectedOptions[0]
    ?.textContent;

async function choose(action: string) {
  fireEvent.click(await screen.findByRole('button', { name: 'Model line' }));
  fireEvent.click(screen.getByRole('menuitem', { name: action }));
}

it('leads from an empty workspace to the first project', async () => {
  projects = [];
  open('/projects');
  fireEvent.click(await screen.findByRole('button', { name: 'Create your first project' }));
  fireEvent.click(screen.getByRole('button', { name: 'Create project' }));
  expect(await screen.findByText('Enter a name.')).toBeTruthy();
  for (const [label, value] of [
    ['Name', 'Sample: First'],
    ['Business unit', 'Sample: Insurance'],
    ['Owner', 'Dana (made up)'],
  ] as const) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  }
  fireEvent.click(screen.getByRole('button', { name: 'Create project' }));
  expect(await screen.findByRole('heading', { level: 1, name: 'Sample: First' })).toBeTruthy();
  expect(await screen.findByText('No model lines yet')).toBeTruthy();
  await waitFor(() => expect(chosen()).toBe('Sample: First'));
});

it('shows a new project at the top, also when the engine is slow to list the old ones', async () => {
  let release: () => void = () => undefined;
  const late = new Promise<void>((resolve) => {
    release = resolve;
  });
  const quick = request.getMockImplementation() as Bridge['request'];
  // The frame asks before the project is made, and gets that old answer after it.
  request.mockImplementation(async (asked) => {
    const found = await quick(asked);
    if (asked.path.includes('archived=true') && projects.length === 2) await late;
    return found;
  });
  open('/projects/all?project=p1');
  fireEvent.click(
    (await screen.findAllByRole('button', { name: 'Create a project' }))[0] as Element,
  );
  for (const label of ['Name', 'Business unit', 'Owner']) {
    fireEvent.change(screen.getByLabelText(label), { target: { value: 'Sample: Zebra' } });
  }
  fireEvent.click(screen.getByRole('button', { name: 'Create project' }));
  expect(await screen.findByRole('heading', { level: 1, name: 'Sample: Zebra' })).toBeTruthy();
  release();
  await waitFor(() => expect(chosen()).toBe('Sample: Zebra'));
  request.mockImplementation(quick);
});

it('opens the project that a line belongs to, whatever was open before', async () => {
  localStorage.setItem('nx.project', 'p1');
  open('/projects/lines/l2');
  expect(await screen.findByRole('heading', { level: 1, name: 'Answer letters' })).toBeTruthy();
  await waitFor(() => expect(chosen()).toBe('Sample: Service'));
  expect(window.location.hash).toBe('#/projects/lines/l2?project=p2');
});

it('names the running job, and does not offer to delete', async () => {
  loss.blockers = [
    { reason: 'The run “Try 3” is still running.', next_step: 'Stop it first.', job_id: 'j1' },
  ];
  open('/projects/lines/l1');
  await choose('Delete');
  const dialog = within(await screen.findByRole('dialog'));
  expect(await dialog.findByText(/The run “Try 3” is still running. Stop it first./)).toBeTruthy();
  expect(dialog.queryByRole('button', { name: /^Delete/ })).toBeNull();
  // Once it has ended, the same dialog goes on.
  loss.blockers = [];
  fireEvent.click(dialog.getByRole('button', { name: 'Check again' }));
  expect(await screen.findByRole('button', { name: 'Delete model line' })).toBeTruthy();
});

it('says what is lost and what stays, and asks for the name', async () => {
  loss.deleted = [{ kind: 'test sets', count: 2, kept_because: null }];
  loss.kept = [
    { kind: 'datasets', count: 1, kept_because: 'The line “Answer letters” uses it too.' },
  ];
  open('/projects/lines/l1');
  await choose('Delete');
  const dialog = within(await screen.findByRole('alertdialog'));
  expect(dialog.getByText('test sets: 2')).toBeTruthy();
  expect(dialog.getByText(/datasets: 1. The line “Answer letters” uses it too./)).toBeTruthy();
  const button = dialog.getByRole('button', { name: 'Delete model line' });
  expect(button.getAttribute('aria-disabled')).toBe('true');
  fireEvent.change(dialog.getByLabelText(/^Type/), { target: { value: 'Claims triage' } });
  fireEvent.click(button);
  await waitFor(() =>
    expect(request.mock.calls.map(([call]) => [call.method, call.path])).toContainEqual([
      'DELETE',
      '/api/v1/projects/lines/l1?confirm_name=Claims%20triage',
    ]),
  );
});

it('says so when a line is not there any more', async () => {
  open('/projects/lines/gone');
  expect(await screen.findByText('It is not there.')).toBeTruthy();
});

const LINE = '/projects/lines/l1?project=p1';

it('shows both runs of a stage, why a stage is out of date, and a part that is off', async () => {
  const running = (run_id: string, name: string) => ({
    run_id,
    name,
    job_id: null,
    started_at: null,
  });
  stages = [
    stage({
      state: 'running',
      reason: '2 runs are active.',
      active_runs: [running('a', 'Sample 7B'), running('b', 'Sample 3B')],
    }),
    stage({
      stage: 'evaluate',
      number: 5,
      title: 'Evaluate',
      state: 'out_of_date',
      reported_state: 'done',
      reason: 'Train changed after this step was done.',
      screen_path: '/evaluation?project=p1&line=l1',
    }),
    stage({
      stage: 'monitor',
      number: 8,
      title: 'Monitor',
      state: 'not_available',
      reason: 'This part of the app is switched off.',
      next_step: null,
      screen_path: null,
    }),
  ];
  open(`${LINE}&view=pipeline`);
  const diagram = await screen.findByRole('list', { name: 'Pipeline' });
  const [train, evaluate, monitor] = Array.from(diagram.children) as HTMLElement[];
  if (!train || !evaluate || !monitor) throw new Error('A stage is missing.');
  expect(train.getAttribute('aria-current')).toBe('step');
  expect(within(train).getByText('Running')).toBeTruthy();
  const active = within(train).getByRole('list', { name: 'Running now' });
  expect(Array.from(active.children, (it) => it.textContent)).toEqual(['Sample 7B', 'Sample 3B']);
  expect(within(evaluate).getByText('Out of date')).toBeTruthy();
  expect(within(evaluate).getByText('Train changed after this step was done.')).toBeTruthy();
  expect(within(evaluate).getByRole('link').getAttribute('href')).toBe(
    '#/evaluation?project=p1&line=l1',
  );
  expect(within(monitor).getByText('Not available')).toBeTruthy();
  expect(within(monitor).queryByRole('link')).toBeNull();
  // The row of steps at the top says the same.
  const steps = within(screen.getByRole('list', { name: 'Steps' })).getAllByRole('listitem');
  expect(steps.map((it) => it.textContent)).toEqual([
    '4. TrainRunning',
    '5. EvaluateOut of date',
    '8. MonitorNot available',
  ]);
});

it('loads the stages again when a part reports a change', async () => {
  let send: (topic: string) => void = () => undefined;
  const subscribe: NxBridge['events']['subscribe'] = ({ topics }, onEvent) => {
    if (topics?.includes('training')) send = (topic) => onEvent({ id: '1', topic, data: {} });
    return () => undefined;
  };
  window.nx = { request, events: { subscribe } };
  open(`${LINE}&view=pipeline`);
  const diagram = await screen.findByRole('list', { name: 'Pipeline' });
  stages = [stage({ state: 'done', reason: 'One version is trained.' })];
  send('training.run_finished');
  expect(await within(diagram).findByText('Done')).toBeTruthy();
});

it('names what started a run, and leads to its job and its result', async () => {
  entries = [
    {
      id: 'e1',
      summary: 'Started',
      outcome: 'started',
      reason: null,
      at: '2026-12-25T09:00:00Z',
      closed_from: null,
      closed_from_is_known: false,
    },
    {
      id: 'e2',
      summary: 'The app was closed.',
      outcome: 'interrupted',
      reason: null,
      at: '2026-12-25T09:01:00Z',
      closed_from: '2026-12-25T09:00:30Z',
      closed_from_is_known: false,
    },
  ];
  open(`${LINE}&view=log`);
  const log = await screen.findByRole('grid', { name: 'Run log' });
  const row = (await within(log).findByText('Trained Sample 7B')).closest('[role=row]');
  expect(row?.textContent).toContain('Person: Dana (made up)');
  expect(row?.textContent).toContain('1 min 35 s');
  expect(row?.textContent).toContain('Succeeded');
  fireEvent.click(within(log).getByText('Trained Sample 7B'));
  const panel = await screen.findByRole('dialog', { name: 'Trained Sample 7B' });
  expect(within(panel).getByRole('link', { name: 'Open the result' }).getAttribute('href')).toBe(
    '#/registry?version=v1',
  );
  expect(within(panel).getByRole('link', { name: 'Show the job' }).getAttribute('href')).toBe(
    '#/projects/lines/l1?project=p1&view=log&job=j1',
  );
  const happened = await within(panel).findByRole('list', { name: 'What happened' });
  const [, gap] = within(happened).getAllByRole('listitem');
  expect(gap?.textContent).toMatch(/^From some time after .+ to .+The app was closed\.$/);
});

it('asks the engine for what the filters say, with whole days of this computer', async () => {
  runs = [];
  open(`${LINE}&view=log`);
  expect(await screen.findByText('Nothing has run yet')).toBeTruthy();
  fireEvent.change(screen.getByRole('combobox', { name: 'Step' }), { target: { value: 'train' } });
  fireEvent.change(screen.getByRole('combobox', { name: 'Result' }), {
    target: { value: 'failed' },
  });
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-12-24' } });
  fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-12-24' } });
  await waitFor(() => {
    const last = request.mock.calls.map(([it]) => it.path).findLast((it) => it.includes('/runs?'));
    const query = new URL(last ?? '', 'http://engine').searchParams;
    expect(query.get('stage')).toBe('train');
    expect(query.getAll('outcome')).toEqual(['failed']);
    expect(query.get('since')).toBe(new Date(2026, 11, 24).toISOString());
    expect(query.get('until')).toBe(new Date(2026, 11, 25).toISOString());
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Show everything' }));
  expect(await screen.findByText('Nothing has run yet')).toBeTruthy();
});

it('leaves out what the person may not do on the team server', async () => {
  const names = () => screen.queryAllByRole('button').map((one) => one.textContent);
  const items = async (menu: string) => {
    fireEvent.click(screen.getByRole('button', { name: menu }));
    const found = (await screen.findAllByRole('menuitem')).map((one) => one.textContent);
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
    return found;
  };
  rights = { everywhere: [], projects: [{ project_id: 'p1', rights: ['look'] }] };
  open('/projects/lines/l1?project=p1');
  await screen.findByRole('heading', { level: 1, name: 'Claims triage' });
  expect(names()).not.toContain('Model line');
  cleanup();

  rights = { everywhere: [], projects: [{ project_id: 'p1', rights: ['look', 'build'] }] };
  open('/projects?project=p1');
  await screen.findByRole('heading', { level: 1, name: 'Sample: Claims' });
  expect(names()).toContain('Add a model line');
  expect(names()).not.toContain('Project');
  cleanup();
  open('/projects/lines/l1?project=p1');
  await screen.findByRole('heading', { level: 1, name: 'Claims triage' });
  expect(await items('Model line')).toEqual(['Change', 'Archive']);
  cleanup();

  // Who manages one project does not delete it: that needs the right for all projects.
  rights = { everywhere: [], projects: [{ project_id: 'p1', rights: ['look', 'manage'] }] };
  open('/projects?project=p1');
  await screen.findByRole('heading', { level: 1, name: 'Sample: Claims' });
  expect(names()).not.toContain('Add a model line');
  expect(await items('Project')).toEqual(['Change', 'Archive']);
});

it('sends somebody without a role to an admin', async () => {
  rights = { everywhere: [], projects: [] };
  projects = [];
  open('/projects');
  await screen.findByRole('heading', { name: 'You are in no project yet' });
  expect(screen.queryByRole('button', { name: /first project|Practise/ })).toBeNull();
});
