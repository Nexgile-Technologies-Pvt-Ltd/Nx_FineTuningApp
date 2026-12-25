/** The project screens inside the real frame, with a made-up engine. The full way is in e2e/projects.browser.ts. */
import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import { App } from '../../app/App';
import type { Line, Project } from './words';

type Loss = Schemas['LossView'];

const project = (id: string, name: string, archived_at: string | null = null): Project => ({
  id,
  name,
  business_unit: 'Sample: Insurance',
  owner_name: 'Dana (made up)',
  cost_centre: null,
  budget: null,
  data_folder: null,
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

let projects: Project[];
let lines: Line[];
let loss: Loss;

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
  if (parts[1] === 'lines') {
    const found = lines.find((one) => one.id === parts[2]);
    return parts[3] === 'loss' ? loss : found;
  }
  if (parts[2] === 'lines') {
    return { items: lines.filter((one) => one.project_id === parts[1]), next_cursor: null };
  }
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
