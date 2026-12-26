/** The guide inside the real frame, with a made-up engine. The full way is in e2e/guide.browser.ts. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../../shared/bridge';
import { App } from '../../../app/App';
import type { MyRights } from '../../../app/rights';
import type { Line, Project } from '../words';
import { type Guide, STEP_WORDS, type Step, type StepId } from './words';

const IDS = Object.keys(STEP_WORDS) as StepId[];

const step = (id: StepId, more: Partial<Step> = {}): Step => ({
  id,
  number: IDS.indexOf(id) + 1,
  title: `Title of ${id}`,
  state: 'to_do',
  reason: `Reason of ${id}.`,
  next_step: null,
  missing: [],
  screen_path: null,
  changed_at: null,
  asks_user: false,
  can_skip: false,
  said_at: null,
  ...more,
});

const guideWith = (current: StepId | null, more: Partial<Guide> = {}): Guide => ({
  line_id: 'l1',
  line_name: 'Claims triage',
  project_id: 'p1',
  is_sample: false,
  started_at: '2026-12-25T09:00:00Z',
  is_open: true,
  starts_from: 'documents',
  steps: IDS.map((id) =>
    step(id, IDS.indexOf(id) < (current ? IDS.indexOf(current) : 10) ? { state: 'done' } : {}),
  ),
  current,
  stop: null,
  cannot_train_because: null,
  ...more,
});

const withStep = (guide: Guide, id: StepId, more: Partial<Step>): Guide => ({
  ...guide,
  steps: guide.steps.map((one) => (one.id === id ? { ...one, ...more } : one)),
});

let guide: Guide;
let projects: Project[];
let rights: MyRights | undefined;
const sent: { method: string; path: string; body: unknown }[] = [];

const project = (id: string, name: string, is_sample = false): Project => ({
  id,
  name,
  business_unit: 'Sample: Insurance',
  owner_name: 'Dana (made up)',
  cost_centre: null,
  budget: null,
  data_folder: null,
  is_sample,
  created_at: '2026-12-25T09:00:00Z',
  updated_at: '2026-12-25T09:00:00Z',
  archived_at: null,
});

const LINE: Line = {
  id: 'l1',
  project_id: 'p1',
  name: 'Claims triage',
  task_description: 'Sort claims by urgency.',
  owner_name: 'Dana (made up)',
  stage: 'connect',
  created_at: '2026-12-25T09:00:00Z',
  updated_at: '2026-12-25T09:00:00Z',
  archived_at: null,
  read_only_reason: null,
};

const MODULES = ['projects', 'fit', 'sources', 'datasets', 'compute'];

function answer({ method, path, body }: EngineRequest): unknown {
  const { pathname } = new URL(path, 'http://engine');
  if (method !== 'GET') sent.push({ method, path: pathname, body: JSON.parse(body || 'null') });
  const parts = pathname.split('/').slice(3);
  if (parts[0] === 'core') {
    return {
      modules: MODULES.map((name) => ({ name, title: name, source: 'real' })),
      sample_data_from: [],
    };
  }
  if (parts[0] === 'security') return rights;
  if (parts[0] !== 'projects') return undefined;
  if (parts[1] === 'sample') {
    projects.push(project('p9', 'Practice: expense claims', true));
    guide = guideWith('fit', { project_id: 'p9', line_id: 'l9', is_sample: true, is_open: false });
    return { project_id: 'p9', line_id: 'l9' };
  }
  if (parts[1] === 'lines' && parts[3] === 'guide') {
    if (method === 'PUT' && !parts[4]) guide = { ...guide, ...JSON.parse(body ?? '{}') };
    return guide;
  }
  if (parts[1] === 'lines') return LINE;
  if (parts[2] === 'guide') {
    return { guide: guide.is_open && guide.project_id === parts[1] ? guide : null };
  }
  if (parts[1]) return projects.find((one) => one.id === parts[1]);
  return { items: projects, next_cursor: null };
}

const request = vi.fn<Bridge['request']>(async (asked) => {
  const found = answer(asked);
  const missing = { code: 'sample.missing', detail: 'It is not there.', next_step: 'Go on.' };
  return {
    status: found ? 200 : 404,
    contentType: 'application/json',
    body: JSON.stringify(found ?? missing),
  };
});

beforeEach(() => {
  window.scrollTo = () => undefined;
  localStorage.clear();
  sent.length = 0;
  window.nx = { request };
  projects = [project('p1', 'Sample: Claims')];
  guide = guideWith('connect');
  rights = undefined;
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

function open(address: string) {
  window.location.hash = `#${address}`;
  render(<App />);
}

const bar = () => screen.findByRole('region', { name: 'Guide' });

it.each(IDS)('says for "%s" what the app does and what the user decides', async (id) => {
  guide = guideWith(id);
  open('/projects/all');
  const shown = within(await bar());
  expect(
    shown.getByText(new RegExp(`Step ${IDS.indexOf(id) + 1} of 10: Title of ${id}`)),
  ).toBeTruthy();
  expect(shown.getByRole('list', { name: 'The app will' }).children.length).toBeGreaterThan(0);
  expect(shown.getByRole('list', { name: 'You decide' }).children.length).toBeGreaterThan(0);
});

it('leads to the real screen, and stays above it without the button', async () => {
  open('/projects/all');
  fireEvent.click(within(await bar()).getByRole('button', { name: 'Open the sources' }));
  await waitFor(() => expect(window.location.hash).toBe('#/sources?project=p1&line=l1'));
  const above = within(await bar());
  expect(above.queryByRole('button', { name: 'Open the sources' })).toBeNull();
  expect(above.getByText(/Step 3 of 10/)).toBeTruthy();
});

it('is not shown twice on its own page, and not at all when it was left', async () => {
  open('/projects/lines/l1/guide');
  const steps = await screen.findByRole('list', { name: 'Steps of the guide' });
  expect(steps.children).toHaveLength(10);
  expect(screen.queryByRole('region', { name: 'Guide' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Leave the guide' }));
  await waitFor(() =>
    expect(sent.at(-1)).toMatchObject({ method: 'PUT', body: { is_open: false } }),
  );
});

it('can be left on any screen, and says where it is found again', async () => {
  open('/projects/all');
  fireEvent.click(within(await bar()).getByRole('button', { name: 'Leave the guide' }));
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Guide' })).toBeNull());
  expect(screen.getByText(/The page of the model line opens it again/)).toBeTruthy();
});

it('asks what the user has, and goes to the first step that is left', async () => {
  guide = withStep(
    guideWith('build_dataset', { started_at: null, is_open: false }),
    'build_dataset',
    {
      screen_path: '/datasets?line=l1',
    },
  );
  open('/projects/lines/l1/guide');
  fireEvent.click(await screen.findByRole('radio', { name: 'Questions with right answers' }));
  fireEvent.click(screen.getByRole('button', { name: 'Start the guide' }));
  await waitFor(() => expect(window.location.hash).toBe('#/datasets?line=l1'));
  expect(sent.at(-1)?.body).toEqual({ is_open: true, starts_from: 'examples' });
});

it('stops with "do not fine-tune", with the reason and what to do instead', async () => {
  guide = withStep(guideWith('fit', { stop: 'do_not_fine_tune' }), 'fit', {
    state: 'stopped',
    reason: 'Sample: a small stock model passes with 94 of 100.',
    next_step: 'Send this task to the small model.',
  });
  open('/projects/all');
  const shown = within(await bar());
  expect(shown.getByText('Do not fine-tune this task')).toBeTruthy();
  expect(shown.getByText(/94 of 100\. Send this task to the small model\./)).toBeTruthy();
  expect(shown.queryByText('The app will')).toBeNull();
});

it('offers a GPU server when nothing here can train', async () => {
  guide = withStep(
    guideWith('train', { stop: 'cannot_train', cannot_train_because: 'Sample: no GPU.' }),
    'train',
    { state: 'stopped', reason: 'Sample: no GPU.', next_step: 'Add a server.' },
  );
  open('/projects/all');
  fireEvent.click(within(await bar()).getByRole('button', { name: 'Add a GPU server' }));
  await waitFor(() => expect(window.location.hash).toBe('#/compute'));
});

it('says early that this computer cannot train', async () => {
  guide = guideWith('connect', { cannot_train_because: 'Sample: no GPU.' });
  open('/projects/all');
  expect(within(await bar()).getByText(/Good to know now: Sample: no GPU\./)).toBeTruthy();
});

it('lets the user say what the app cannot see', async () => {
  guide = withStep(guideWith('connect'), 'connect', { asks_user: true });
  open('/projects/all');
  fireEvent.click(within(await bar()).getByRole('button', { name: 'This step is done' }));
  await waitFor(() =>
    expect(sent.at(-1)).toEqual({
      method: 'PUT',
      path: '/api/v1/projects/lines/l1/guide/steps/connect',
      body: { is_done: true },
    }),
  );
});

it('lets someone who practises skip a step, and says at the end that this was practice', async () => {
  projects = [project('p1', 'Practice', true)];
  guide = withStep(guideWith('evaluate', { is_sample: true }), 'evaluate', {
    state: 'needs_attention',
    asks_user: true,
    can_skip: true,
  });
  open('/projects/all');
  expect(within(await bar()).queryByRole('button', { name: 'This step is done' })).toBeNull();
  fireEvent.click(within(await bar()).getByRole('button', { name: 'Skip this step' }));
  await waitFor(() =>
    expect(sent.at(-1)?.path).toBe('/api/v1/projects/lines/l1/guide/steps/evaluate'),
  );
  cleanup();
  guide = guideWith(null, { is_sample: true });
  open('/projects/lines/l1/guide');
  expect(await screen.findByText('You have seen the whole way')).toBeTruthy();
});

it('can be made short, and stays so', async () => {
  open('/projects/all');
  fireEvent.click(within(await bar()).getByRole('button', { name: 'Say less' }));
  expect(within(await bar()).queryByText('The app will')).toBeNull();
  cleanup();
  open('/projects/all');
  const more = within(await bar()).getByRole('button', { name: 'Say more' });
  expect(more.getAttribute('aria-expanded')).toBe('false');
});

it('begins in an empty workspace with the practice project, and marks every screen of it', async () => {
  projects = [];
  guide = guideWith('fit', { is_open: false });
  open('/projects');
  fireEvent.click(await screen.findByRole('button', { name: 'Practise on made-up data' }));
  expect(await screen.findByRole('heading', { level: 1, name: /^Guide/ })).toBeTruthy();
  expect(await screen.findByText(/This is the practice project/)).toBeTruthy();
  expect((await screen.findAllByText('For practice')).length).toBeGreaterThan(0);
  expect(await screen.findByRole('button', { name: 'Save the practice file' })).toBeTruthy();
  // Someone who practises has a file, so nobody asks for documents.
  expect(screen.queryByRole('group', { name: 'What do you have?' })).toBeNull();
});

it('shows no practice words and files next to real work', async () => {
  guide = guideWith('build_dataset');
  open('/projects/all');
  const shown = within(await bar());
  expect(shown.queryByText('For practice')).toBeNull();
  expect(shown.queryByRole('button', { name: 'Save the practice file' })).toBeNull();
  expect(screen.queryByText(/This is the practice project/)).toBeNull();
});

it('is not shown to people who only look, because they could not close it', async () => {
  rights = { everywhere: [], projects: [{ project_id: 'p1', rights: ['look'] }] };
  guide = withStep(guide, 'connect', { asks_user: true });
  open('/projects/lines/l1/guide');
  await screen.findByRole('list', { name: 'Steps of the guide' });
  for (const name of [/guide$/, 'Go on', 'This step is done']) {
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
  cleanup();
  open('/projects/all');
  await screen.findByRole('heading', { level: 1, name: 'All projects' });
  expect(screen.queryByRole('region', { name: 'Guide' })).toBeNull();
});
