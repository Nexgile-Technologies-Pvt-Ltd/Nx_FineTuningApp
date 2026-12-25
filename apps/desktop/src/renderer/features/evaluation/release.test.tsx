/** The screens for a release, against an engine that the test plays. All data is made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { amount, pointsWords } from './release-words';
import { ReleaseCheckScreen } from './ReleaseCheckScreen';
import { ReleaseRulesScreen } from './ReleaseRulesScreen';
import { RunRelease } from './RunRelease';
import type { Run } from './run-words';

const BASE = '/api/v1/evaluation';
const SET = '01900000-0000-7000-8000-000000000b01';
const RUN = '01900000-0000-7000-8000-000000000b02';
const LINE = '01900000-0000-7000-8000-000000000b03';
const VERSION = '01900000-0000-7000-8000-000000000b04';

const rule = (name: string, status: string, title: string, more: object = {}) => ({
  rule: name,
  status,
  title,
  detail: `Sample detail of “${title}”.`,
  value: null,
  limit: null,
  unit: '',
  distance: null,
  slice: null,
  next_step: null,
  ...more,
});
const rules = [
  rule('critical_cases', 'failed', 'No critical case fails', {
    value: 1,
    limit: 0,
    unit: 'cases',
    distance: -1,
  }),
  rule('slice_floor', 'passed', '“Motor” passes at least 80%', {
    slice: 'Motor',
    value: 0.804,
    limit: 0.8,
    unit: 'rate',
    distance: 0.004,
  }),
  rule('slice_floor', 'not_enough_cases', '“Travel” passes at least 80%', {
    slice: 'Travel',
    value: 0.7,
    limit: 0.8,
    unit: 'rate',
    distance: -0.1,
    next_step: 'Add about 12 cases.',
  }),
  rule('reference_margin', 'passed', 'At most 5 points behind the frontier model', {
    value: -0.031,
    limit: -0.05,
    unit: 'points',
    distance: 0.019,
  }),
  rule('no_step_back', 'skipped', 'No step back from the live version'),
];
const gateReport = (gate: object = {}) => ({
  gate: {
    id: '01900000-0000-7000-8000-000000000b05',
    version_id: VERSION,
    line_id: LINE,
    status: 'not_passed',
    summary: 'Not ready: No critical case fails. 1 of 5 critical cases did not pass.',
    next_step: 'Open the critical cases that failed.',
    decided_at: '2026-12-01T09:00:00Z',
    rules,
    run_id: RUN,
    safety_run_id: null,
    test_set_id: SET,
    test_set_version: 3,
    policy_version: 2,
    policy_change_reason: 'A sample customer accepts less',
    earlier: [
      {
        gate_id: '01900000-0000-7000-8000-000000000b06',
        status: 'out_of_date',
        decided_at: '2026-11-01T09:00:00Z',
        policy_version: 1,
        policy_change_reason: null,
        summary: 'This version passed before.',
      },
    ],
    ...gate,
  },
  version_name: 'Sample line v3',
  test_set_name: 'Sample claims',
  currency: 'EUR',
});
const testSet = (id: string, name: string, kind: string) => ({
  id,
  line_id: LINE,
  name,
  version: 1,
  created_at: '2026-12-01T09:00:00Z',
  open_cases: 100,
  blind_cases: 20,
  critical_cases: 5,
  blind_state: 'blind',
  blind_runs_used: 0,
  blind_run_limit: 10,
  slices: [
    { name: 'Motor', cases: 60, warning: null },
    { name: 'Travel', cases: 60, warning: null },
  ],
  kind,
});
const policy = {
  test_set_id: null,
  floor: 0.8,
  slice_floors: {},
  margin: 0.05,
  blind: true,
  safety_floors: {},
  latency_p95_ms: null,
  cost_per_1000_cases_micros: null,
  currency: null,
  general: 'warn',
  general_limit: 0.05,
};
const first = {
  line_id: LINE,
  number: 1,
  policy,
  reason: 'The rules that every model line starts with',
  created_at: null,
};
const second = {
  ...first,
  number: 2,
  policy: { ...policy, floor: 0.7, margin: null, slice_floors: { Travel: 0 } },
  reason: 'A sample customer accepts less',
  created_at: '2026-12-01T09:00:00Z',
};
const releaseRules = (more: object = {}) => ({
  current: first,
  versions: [first],
  test_set: testSet(SET, 'Sample claims', 'quality'),
  safety_set: null,
  general_set: null,
  ...more,
});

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

const show = (element: React.ReactNode) =>
  render(
    <MemoryRouter>
      <Routes>
        <Route path="*" element={element} />
      </Routes>
    </MemoryRouter>,
  );
const screenOf = (
  Screen: (props: ScreenProps) => React.ReactNode,
  params: Record<string, string>,
) => show(<Screen params={params} query={new URLSearchParams()} />);

const showRules = (answers: Answers = {}, rulesNow = releaseRules()) => {
  const request = playEngine({
    [`GET ${BASE}/lines/${LINE}/release-rules`]: () => [200, rulesNow],
    [`GET ${BASE}/test-sets`]: () => [
      200,
      {
        items: [
          { test_set: testSet(SET, 'Sample claims', 'quality'), line_name: 'Sample line' },
          { test_set: testSet(RUN, 'Safety', 'safety'), line_name: 'Sample line' },
        ],
      },
    ],
    [`GET ${BASE}/safety-suite`]: () => [
      200,
      {
        version: 1,
        groups: [{ name: 'Bias', cases: 240, floor: 0.5 }],
        languages: ['English'],
        limits: [],
        sources: [],
      },
    ],
    ...answers,
  });
  screenOf(ReleaseRulesScreen, { lineId: LINE });
  return request;
};

const openForm = async () => {
  await screen.findByText('In use: version 1');
  fireEvent.click(screen.getByRole('button', { name: 'Change the rules' }));
  return within(screen.getByRole('dialog', { name: 'Change the rules for a release' }));
};

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.open = false;
  };
});
afterEach(cleanup);

it('names the rule, the reason and the next step when a version cannot be released', async () => {
  playEngine({ [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport()] });
  screenOf(ReleaseCheckScreen, { id: VERSION });
  const refusal = within(
    await screen.findByRole('group', { name: 'This version cannot be released.' }),
  );
  expect(refusal.getByText('No critical case fails')).toBeTruthy();
  expect(refusal.getByText(/Sample detail of .* 1 more rule is not met\./)).toBeTruthy();
  expect(refusal.getByText('Open the critical cases that failed.')).toBeTruthy();
  expect(screen.getByRole('heading', { name: 'Release check of Sample line v3' })).toBeTruthy();
});

it('offers the same question to a build pipeline, as a script', async () => {
  let saved: Blob | null = null;
  URL.createObjectURL = (content) => {
    saved = content as Blob;
    return 'blob:script';
  };
  URL.revokeObjectURL = () => undefined;
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockReturnValue(undefined);
  playEngine({ [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport()] });
  screenOf(ReleaseCheckScreen, { id: VERSION });
  expect(await screen.findByText(`python3 release_check.py ${VERSION}`)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Save the script' }));
  await waitFor(() => expect(saved).not.toBeNull());
  expect(await (saved as unknown as Blob).text()).toContain('The exit code is 0 only when');
  click.mockRestore();
});

it('shows every rule with value, limit and room left, the worst first', async () => {
  playEngine({ [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport()] });
  screenOf(ReleaseCheckScreen, { id: VERSION });
  const table = await screen.findByRole('grid', { name: 'Rules for a release' });
  const rows = within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole('gridcell')
        .slice(0, 5)
        .map((cell) => cell.textContent),
    );
  expect(rows).toEqual([
    ['No critical case fails', 'Not met', '1', '0', '-1'],
    ['“Travel” passes at least 80%', 'Not enough cases', '70%', '80%', '-10 points'],
    ['“Motor” passes at least 80%', 'Met', '80.4%', '80%', '0.4 points'],
    ['At most 5 points behind the frontier model', 'Met', '-3.1 points', '-5 points', '1.9 points'],
    ['No step back from the live version', 'Does not apply', '–', '–', '–'],
  ]);
  expect(within(table).getByText('Add about 12 cases.')).toBeTruthy();
});

it('keeps the earlier results and the reason for the rules in sight', async () => {
  playEngine({ [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport()] });
  screenOf(ReleaseCheckScreen, { id: VERSION });
  expect(await screen.findByText('A sample customer accepts less')).toBeTruthy();
  const earlier = within(screen.getByRole('grid', { name: 'Earlier results' }));
  expect(earlier.getByText('Out of date')).toBeTruthy();
  expect(earlier.getByText('This version passed before.')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Version 2' }).getAttribute('href')).toBe(
    `/evaluation/lines/${LINE}/rules`,
  );
});

it('says that a version may be released only when it passed', async () => {
  const gate = { status: 'passed', summary: 'This version passed all 9 rules that apply.' };
  playEngine({ [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport(gate)] });
  screenOf(ReleaseCheckScreen, { id: VERSION });
  expect(await screen.findByText('This version may be released.')).toBeTruthy();
  expect(screen.queryByRole('group', { name: /cannot be released/ })).toBeNull();
});

it('leads to the test sets when nothing was tested', async () => {
  const gate = {
    status: 'not_measured',
    summary: 'This model line has no test set that decides about a release.',
    rules: [],
    run_id: null,
    test_set_id: null,
    test_set_version: null,
    earlier: [],
  };
  playEngine({ [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport(gate)] });
  screenOf(ReleaseCheckScreen, { id: VERSION });
  const link = await screen.findByRole('link', { name: 'Go to the test sets' });
  expect(link.getAttribute('href')).toBe(`/evaluation?line=${LINE}`);
  expect(screen.queryByRole('grid')).toBeNull();
});

it('shows the rules, and what each version of them changed', async () => {
  showRules({}, releaseRules({ current: second, versions: [second, first] }));
  expect(await screen.findByText('In use: version 2')).toBeTruthy();
  expect(screen.getByText('What was not measured', { exact: false })).toBeTruthy();
  const history = within(screen.getByRole('grid', { name: 'Versions of the rules' }));
  expect(history.getByText('Every category passes at least: 80% → 70%')).toBeTruthy();
  expect(
    history.getByText('Against the frontier model: At most 5 points behind → Not asked'),
  ).toBeTruthy();
  expect(
    history.getByText('Other floors for categories: None → Travel: does not decide'),
  ).toBeTruthy();
  expect(screen.getByText(/It has no safety cases yet/)).toBeTruthy();
  expect(screen.getByText(/It has no tests of general skills yet/)).toBeTruthy();
  expect(screen.getByText('A warning at a drop of more than 5 points')).toBeTruthy();
});

it('shows a warning without calling the version blocked', async () => {
  const gate = {
    status: 'passed',
    summary: 'This version passed all 2 rules that apply.',
    rules: [
      rule('slice_floor', 'passed', '“Motor” passes at least 80%', { slice: 'Motor' }),
      rule('general_skills', 'warning', 'General skills drop by at most 5 points'),
    ],
    general_run_id: SET,
  };
  playEngine({ [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport(gate)] });
  screenOf(ReleaseCheckScreen, { id: VERSION });
  expect(await screen.findByText('This version may be released.')).toBeTruthy();
  const table = within(screen.getByRole('grid', { name: 'Rules for a release' }));
  expect(table.getByText('Warning')).toBeTruthy();
  const link = screen.getByRole('link', { name: 'Open the run about general skills' });
  expect(link.getAttribute('href')).toBe(`/evaluation/runs/${SET}`);
});

it('changes the rules only with a reason', async () => {
  const request = showRules({
    [`PUT ${BASE}/lines/${LINE}/release-rules`]: () => [200, releaseRules()],
  });
  const form = await openForm();
  fireEvent.change(form.getByLabelText('Every category passes at least'), {
    target: { value: '90' },
  });
  fireEvent.click(form.getByRole('button', { name: 'Save as a new version' }));
  expect(await form.findByText('Say why the rules change.')).toBeTruthy();
  expect(request.mock.calls.some(([sent]) => sent.method === 'PUT')).toBe(false);

  fireEvent.change(form.getByLabelText('Reason'), { target: { value: 'Sample reason' } });
  fireEvent.change(form.getByLabelText('Travel (optional)'), { target: { value: '0' } });
  fireEvent.change(form.getByLabelText('95 of 100 answers take at most (optional)'), {
    target: { value: '1.5' },
  });
  fireEvent.change(form.getByLabelText('When tuning cost the model general skills'), {
    target: { value: 'block' },
  });
  fireEvent.change(form.getByLabelText('General skills may drop by at most'), {
    target: { value: '10' },
  });
  fireEvent.click(form.getByRole('button', { name: 'Save as a new version' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([sent]) => sent.method === 'PUT')).toBe(true),
  );
  const sent = request.mock.calls.find(([call]) => call.method === 'PUT')?.[0];
  expect(JSON.parse(String(sent?.body))).toEqual({
    base_version: 1,
    reason: 'Sample reason',
    policy: {
      ...policy,
      floor: 0.9,
      slice_floors: { Travel: 0 },
      latency_p95_ms: 1500,
      general: 'block',
      general_limit: 0.1,
    },
  });
});

it('refuses numbers that make no sense, beside the field', async () => {
  const request = showRules();
  const form = await openForm();
  const type = (label: string, value: string) =>
    fireEvent.change(form.getByLabelText(label), { target: { value } });
  type('Every category passes at least', '100');
  type('Motor (optional)', 'many');
  type('At most this far behind the frontier model', '0');
  type('1,000 cases cost at most (optional)', '12');
  type('Currency', 'euro');
  type('Reason', 'Sample reason');
  fireEvent.click(form.getByRole('button', { name: 'Save as a new version' }));
  expect(await form.findByText('Enter a number from 1 to 99.')).toBeTruthy();
  expect(form.getByText('Enter a number from 0 to 99 for Motor.')).toBeTruthy();
  expect(form.getByText('Enter a number from 1 to 100.')).toBeTruthy();
  expect(form.getByText(/three letters of a currency/)).toBeTruthy();
  expect(request.mock.calls.some(([sent]) => sent.method === 'PUT')).toBe(false);
});

const run = (subject: object) =>
  ({ id: RUN, line_id: LINE, subject: { label: 'Sample', settings: {}, ...subject } }) as Run;

it('says on the page of a run whether the version may be released', async () => {
  playEngine({
    [`GET ${BASE}/versions/${VERSION}/gate`]: () => [200, gateReport({ run_id: SET })],
  });
  show(<RunRelease run={run({ kind: 'version', version_id: VERSION })} isAboutTuning={false} />);
  expect(await screen.findByText('Not passed')).toBeTruthy();
  expect(screen.getByText(/This run does not decide/)).toBeTruthy();
  expect(screen.getByRole('link', { name: 'See every rule' })).toBeTruthy();
});

it('says whether an untuned model would meet the rules', async () => {
  const assessment = {
    run_id: RUN,
    status: 'not_passed',
    summary: 'Sample summary.',
    rules,
    policy_version: 1,
    is_current: false,
  };
  playEngine({
    [`GET ${BASE}/runs/${RUN}/assessment`]: () => [200, { assessment, currency: null }],
  });
  show(<RunRelease run={run({ kind: 'stock_model', model_id: 'sample' })} isAboutTuning={false} />);
  expect(await screen.findByText('It does not meet the rules for a release')).toBeTruthy();
  expect(screen.getByText(/This run used another test set/)).toBeTruthy();
});

it('shows a value in its own unit', () => {
  expect(pointsWords(0.01)).toBe('1 point');
  expect(amount(1200, 'ms', null)).toMatch(/1/);
  expect(amount(2_500_000, 'micros', 'EUR')).toMatch(/2\.50/);
  expect(amount(2_500_000, 'micros', null)).toBeNull();
  expect(amount(null, 'rate', null)).toBeNull();
});
