/** Own graders and the export of a run, against an engine that the test plays. All data is made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { GradersScreen } from './GradersScreen';
import { OwnGradersScreen } from './OwnGradersScreen';
import { RunScreen } from './RunScreen';
import { TestSetScreen } from './TestSetScreen';

const BASE = '/api/v1/evaluation';
const LINE = '01900000-0000-7000-8000-000000000011';
const PROJECT = '01900000-0000-7000-8000-000000000001';
const SET = '01900000-0000-7000-8000-000000000901';
const RUN = '01900000-0000-7000-8000-000000000a01';
const [OLD, NEW] = ['01900000-0000-7000-8000-000000000c01', '01900000-0000-7000-8000-000000000c02'];
const PACKAGES = `${BASE}/projects/${PROJECT}/grader-packages`;

const old = {
  id: OLD,
  project_id: PROJECT,
  name: 'right-department',
  version: '1.0.0',
  title: 'Right department',
  description: 'The answer names the right department.',
  digest: 'sample',
  examples: 5,
  created_at: '2026-12-01T09:00:00Z',
  newest: false,
  used_by: ['Sample cases'],
};
const newer = { ...old, id: NEW, version: '1.1.0', newest: true, used_by: [] };
const text = (name: string, label: string) => ({ name, label, kind: 'text' });
const kinds = {
  items: [
    { kind: 'exact', label: 'Same text', use_for: 'Short answers.', settings: [] },
    {
      kind: `package:${NEW}`,
      label: 'Right department 1.1.0',
      use_for: 'The answer names the right department.',
      settings: [text('team', 'Team'), text('added', 'A new setting')],
    },
    {
      kind: `package:${OLD}`,
      label: 'Right department 1.0.0',
      use_for: 'The answer names the right department.',
      settings: [text('team', 'Team'), text('gone', 'An old setting')],
      newer_kind: `package:${NEW}`,
    },
  ],
};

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

const standard: Answers = {
  [`GET /api/v1/projects/lines/${LINE}`]: () => [200, { id: LINE, project_id: PROJECT }],
  [`GET ${PACKAGES}`]: () => [200, { items: [newer, old] }],
  [`GET ${BASE}/graders`]: () => [200, kinds],
};

function show(Screen: React.ComponentType<ScreenProps>, path: string, params = {}) {
  const query = new URLSearchParams(path.split('?')[1]);
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="*" element={<Screen params={params} query={query} />} />
      </Routes>
    </MemoryRouter>,
  );
}

const bodies = (request: ReturnType<typeof playEngine>, method: string) =>
  request.mock.calls
    .filter(([sent]) => sent.method === method)
    .map(([sent]) => JSON.parse(sent.body || 'null'));

const saved = vi.fn<(name: string) => void>();

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  // jsdom can neither make the address of a file nor download it.
  URL.createObjectURL = () => 'blob:sample';
  URL.revokeObjectURL = () => undefined;
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    if (this.download) saved(this.download);
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  saved.mockReset();
  window.nx = undefined;
});

const zip = new File(['sample'], 'grader.zip', { type: 'application/zip' });

function choose(file: File) {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]');
  fireEvent.change(input as HTMLInputElement, { target: { files: [file] } });
}

it('adds a package, says that its examples were right, and shows it in the list', async () => {
  let items = [{ ...old, newest: true }];
  const request = playEngine({
    ...standard,
    [`GET ${PACKAGES}`]: () => [200, { items }],
    [`POST ${PACKAGES}`]: () => {
      items = [newer, old];
      return [201, newer];
    },
  });
  show(OwnGradersScreen, `/evaluation/lines/${LINE}/graders`, { lineId: LINE });
  await screen.findByRole('row', { name: /1\.0\.0/ });
  choose(zip);
  await screen.findByText('Right department 1.1.0 was added.');
  expect(screen.getByText(/All 5 examples have the right result/)).toBeTruthy();
  expect(await screen.findByRole('row', { name: /1\.1\.0 Newest/ })).toBeTruthy();
  expect(bodies(request, 'POST')).toEqual([{ content_base64: btoa('sample') }]);
});

it('shows why a package was refused', async () => {
  playEngine({
    ...standard,
    [`GET ${PACKAGES}`]: () => [200, { items: [] }],
    [`POST ${PACKAGES}`]: () => [
      422,
      {
        code: 'evaluation.grader_package_not_valid',
        detail: 'Example 2 should not pass, and it passes.',
        next_step: 'Correct the package.',
      },
    ],
  });
  show(OwnGradersScreen, `/evaluation/lines/${LINE}/graders`, { lineId: LINE });
  await screen.findByText('This project has no graders of its own.');
  choose(zip);
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('Example 2 should not pass, and it passes.');
});

it('removes only a version that no test set uses', async () => {
  const request = playEngine({
    ...standard,
    [`DELETE ${BASE}/grader-packages/${NEW}`]: () => [200, null],
  });
  show(OwnGradersScreen, `/evaluation/lines/${LINE}/graders`, { lineId: LINE });
  const used = await screen.findByRole('row', { name: /1\.0\.0/ });
  const blocked = within(used).getByRole('button', { name: 'Remove' });
  expect(blocked.getAttribute('aria-disabled')).toBe('true');
  expect(used.textContent).toContain('1 test set uses it');
  const free = screen.getByRole('row', { name: /1\.1\.0/ });
  fireEvent.click(within(free).getByRole('button', { name: 'Remove' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Remove it' }));
  await waitFor(() => expect(bodies(request, 'DELETE')).toHaveLength(1));
});

it('saves the sample package as a file', async () => {
  playEngine({ ...standard, [`GET ${BASE}/grader-packages/sample`]: () => [200, 'sample'] });
  show(OwnGradersScreen, `/evaluation/lines/${LINE}/graders`, { lineId: LINE });
  fireEvent.click(await screen.findByRole('button', { name: 'Save a sample package' }));
  await waitFor(() => expect(saved).toHaveBeenCalledWith('sample-grader.zip'));
});

it('tries an own grader with the model line that it belongs to', async () => {
  const request = playEngine({
    ...standard,
    [`POST ${BASE}/graders/try`]: () => [
      200,
      { items: [{ status: 'passed', reason: 'It names Motor.', grades: {} }] },
    ],
  });
  show(GradersScreen, `/evaluation/graders?line=${LINE}&kind=package:${NEW}`);
  const kind = await screen.findByLabelText<HTMLSelectElement>('Kind of grader');
  expect(kind.value).toBe(`package:${NEW}`);
  fireEvent.click(screen.getByRole('button', { name: 'Grade the answers' }));
  await screen.findByText('It names Motor.');
  expect(bodies(request, 'POST')[0]).toMatchObject({
    line_id: LINE,
    graders: [{ kind: `package:${NEW}` }],
  });
  const asked = request.mock.calls.map(([sent]) => sent.path);
  expect(asked).toContain(`${BASE}/graders?line_id=${LINE}`);
});

it('offers the newer version in a test set, and keeps the settings that it still has', async () => {
  const info = {
    test_set: {
      id: SET,
      line_id: LINE,
      name: 'Sample cases',
      version: 2,
      created_at: '2026-12-01T09:00:00Z',
      open_cases: 1,
      blind_cases: 0,
      critical_cases: 0,
      blind_state: 'none',
      blind_runs_used: 0,
      blind_run_limit: 10,
      slices: [],
    },
    reason: 'First version',
    in_use: true,
    system_prompt: null,
    graders: [
      {
        id: 'own',
        kind: `package:${OLD}`,
        name: 'Right department 1.0.0',
        settings: { team: 'Motor', gone: 'x' },
      },
    ],
    grader_rule: 'all',
    corrected_cases: 0,
    deleted_cases: 0,
    overlapping_cases: 0,
  };
  const request = playEngine({
    ...standard,
    [`GET ${BASE}/test-sets/${SET}`]: () => [200, info],
    [`GET ${BASE}/test-sets/${SET}/cases`]: () => [
      200,
      { items: [], next_cursor: null, hidden_blind_cases: 0, deleted_cases: 0 },
    ],
    [`POST ${BASE}/test-sets/${SET}/versions`]: () => [201, { ...info.test_set, version: 3 }],
  });
  show(TestSetScreen, `/evaluation/test-sets/${SET}?tab=graders`, { id: SET });
  await screen.findByText('A newer version of this grader is there.');
  fireEvent.click(screen.getByRole('button', { name: 'Change the graders' }));
  expect(await screen.findByText('Right department 1.1.0 is there.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Use the newer version' }));
  expect(screen.queryByText('Right department 1.1.0 is there.')).toBeNull();
  expect(screen.getByLabelText<HTMLInputElement>(/^Team/).value).toBe('Motor');
  fireEvent.change(screen.getByLabelText('Reason for the change'), {
    target: { value: 'New rule' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save as a new version' }));
  await waitFor(() => expect(bodies(request, 'POST')).toHaveLength(1));
  expect(bodies(request, 'POST')[0].graders).toEqual([
    { id: 'own', kind: `package:${NEW}`, name: '', settings: { team: 'Motor' } },
  ]);
});

it('saves everything about a finished run as one file, and says when it cannot', async () => {
  let answer: [number, unknown] = [200, 'sample'];
  const run = {
    id: RUN,
    line_id: LINE,
    test_set_id: SET,
    test_set_version: 2,
    subject: { kind: 'model', label: 'Sample model', settings: { temperature: 0 } },
    state: 'succeeded',
    included_blind: false,
    created_at: '2026-12-01T09:00:00Z',
    cases_done: 1,
    cases_total: 1,
    score: {
      cases: 1,
      passed: 1,
      failed: 0,
      errors: 0,
      rate: 1,
      interval: { low: 0.025, high: 1, confidence: 0.95, method: 'Clopper-Pearson' },
      warnings: [],
    },
    slices: [],
    critical_cases: 0,
    critical_failures: 0,
    answers_reused: 0,
    warnings: [],
  };
  playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [
      200,
      { run, test_set_name: 'Sample cases', line_name: 'Sample line', grader_names: {} },
    ],
    [`GET ${BASE}/runs/${RUN}/export`]: () => answer,
  });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });
  const button = await screen.findByRole('button', { name: 'Save all results' });
  fireEvent.click(button);
  await waitFor(() => expect(saved).toHaveBeenCalledWith(`test-results-${RUN}.zip`));
  answer = [403, { code: 'sample.refused', detail: 'You may not read cases.', next_step: 'Ask.' }];
  fireEvent.click(button);
  expect(await screen.findByText(/You may not read cases/)).toBeTruthy();
});
