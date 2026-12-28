/**
 * Scenario 5: the honest gate. A candidate that fails one critical case, or has too few cases, is
 * not promoted, and the report says why (#208).
 */
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import type { Page } from '../support/playwright.mjs';
import {
  addTests,
  approve,
  expect,
  type Line,
  makeLine,
  type Sets,
  test,
  testVersion,
  train,
  unwrap,
} from './own-engine';

test.describe.configure({ mode: 'serial' });

const MARGIN = 'At most 5 points behind the frontier model';

/** The four made-up candidates. `results.json` says what each one gets wrong. */
interface Candidate {
  version: string;
  run: string;
}
const found: Record<'good' | 'critical' | 'limit' | 'few', Candidate> = {
  good: { version: '', run: '' },
  critical: { version: '', run: '' },
  limit: { version: '', run: '' },
  few: { version: '', run: '' },
};
let line: Line;
let sets: Sets;

const gateOf = async (engine: EngineClient, version_id: string) =>
  (
    await unwrap(
      engine.GET('/api/v1/evaluation/versions/{version_id}/gate', {
        params: { path: { version_id } },
      }),
    )
  ).gate;

const share = new Intl.NumberFormat('en-US', { style: 'percent', maximumFractionDigits: 1 });
/** What the chart with the gate line says about a category. */
const IN_CHART: Partial<Record<Schemas['RuleStatus'], string>> = {
  passed: 'passes',
  not_enough_cases: 'undecided, because there are not enough cases',
};

/** A warning stops no release, such as the one about general skills that nobody tested. */
const STOPS_NOTHING: Schemas['RuleStatus'][] = ['passed', 'skipped', 'warning'];

/** The rules that stop a release. */
const notMet = (gate: Schemas['GateResult']) =>
  (gate.rules ?? []).filter((rule) => !STOPS_NOTHING.includes(rule.status));

/** The row of a rule on the page “Release check”. */
const ruleRow = (screens: Page, title: string) =>
  screens.getByRole('grid', { name: 'Rules for a release' }).getByRole('row', { name: title });

test('four candidates are trained and tested', async ({ engine }) => {
  line = await makeLine(engine, 'SAMPLE Claims');
  sets = await addTests(engine, line, { open: 120, blind: 40 });
  for (const name of ['good', 'critical', 'limit'] as const) {
    const version = await train(engine, line);
    const run = await testVersion(engine, version, sets.quality, true);
    await testVersion(engine, version, sets.safety, false);
    found[name] = { version, run };
  }
  // Everything that this one was asked is right. It was only asked too little.
  const small = await makeLine(engine, 'SAMPLE Small');
  const few = await addTests(engine, small, { open: 20, blind: 5 });
  const version = await train(engine, small);
  found.few = { version, run: await testVersion(engine, version, few.quality, true) };
  await testVersion(engine, version, few.safety, false);
});

test('only the good one may be released', async ({ screens, goTo, engine }) => {
  for (const [name, { version }] of Object.entries(found)) {
    const gate = await gateOf(engine, version);
    expect(gate.status, name).toBe(name === 'good' ? 'passed' : 'not_passed');
    await goTo(`/evaluation/versions/${version}`);
    const heading = name === 'good' ? 'may be released.' : 'cannot be released.';
    await expect(screens.getByText(`This version ${heading}`)).toBeVisible();
  }
});

test('each report names the rule, the value and the limit', async ({ screens, goTo, engine }) => {
  const expected = {
    critical: ['No critical case fails', 'Not met', '1', '0'],
    limit: [MARGIN, 'Not enough cases', '-9.6 points', '-5 points'],
    few: ['“travel” passes at least 80%', 'Not enough cases', '71.7%', '80%'],
  };
  for (const [name, [title, result, value, limit]] of Object.entries(expected)) {
    const { version } = found[name as keyof typeof expected];
    await goTo(`/evaluation/versions/${version}`);
    const row = ruleRow(screens, title ?? '');
    for (const words of [result, value, limit]) {
      await expect(row.getByRole('gridcell', { name: words, exact: true })).toBeVisible();
    }
  }
  // One critical case is the only thing that stops the second one, and the margin the third one.
  const reasons = async (candidate: Candidate) =>
    notMet(await gateOf(engine, candidate.version)).map((rule) => rule.title);
  expect(await reasons(found.critical)).toEqual(['No critical case fails']);
  expect(await reasons(found.limit)).toEqual([MARGIN]);
});

test('the chart, the report and the decision say the same', async ({ screens, goTo, engine }) => {
  for (const [name, { version, run }] of Object.entries(found)) {
    const gate = await gateOf(engine, version);
    const said = (text: string) => screens.getByText(text, { exact: true }).first();

    // The report of the test: the share that passed, and the result of the rules.
    await goTo(`/evaluation/runs/${run}`);
    await expect(said(gate.summary)).toBeVisible();
    const truth = screens.locator('.ev-number').first();
    const right = await truth.locator('strong').innerText();
    const cases = Number(/of (\d+) passed/.exec(await truth.innerText())?.[1]);

    // The chart with the gate line. Every category has the value and the result of its rule.
    const gateChart = screens.getByRole('figure', { name: gate.summary });
    await gateChart.getByRole('button', { name: 'Show as table' }).click();
    const floors = (gate.rules ?? []).filter((rule) => rule.rule === 'slice_floor');
    expect(floors).toHaveLength(3);
    for (const rule of floors) {
      const row = gateChart.getByRole('row').filter({ hasText: rule.slice ?? '' });
      await expect(row).toContainText(share.format(rule.value ?? 0));
      await expect(row).toContainText(IN_CHART[rule.status] ?? '');
    }

    // The chart of the version with the same share, and the page that says why the version cannot be used.
    await goTo(`/registry/versions/${version}`);
    const chart = screens.getByText(`${right} of ${cases} cases are right.`);
    await expect(chart.first()).toBeVisible();
    for (const rule of notMet(gate)) {
      await expect(screens.getByText(`${rule.title}: ${rule.detail}`)).toBeVisible();
    }

    // The page of the decision. Only the good one can be approved in the normal way.
    const asked = await unwrap(
      engine.POST('/api/v1/registry/versions/{version_id}/release', {
        params: { path: { version_id: version } },
      }),
    );
    await goTo(`/registry/gates/${asked.id}`);
    await expect(said(gate.summary)).toBeVisible();
    expect(asked.problems.map((problem) => problem.reason)).toEqual(
      notMet(gate).map((rule) => `${rule.title}: ${rule.detail}`),
    );
    const approve = screens.getByRole('radio', { name: 'Approve', exact: true });
    await expect(approve).toHaveCount(name === 'good' ? 1 : 0);
  }
});

test('the API does not serve a failed one, and names the rule', async ({ engine }) => {
  const { version } = found.critical;
  const path = { params: { path: { version_id: version } } };
  const asked = await unwrap(engine.POST('/api/v1/registry/versions/{version_id}/release', path));
  const refused = await approve(engine, asked.id, 'Sample: it is good enough').catch((it) => it);
  expect(refused.code).toBe('registry.gate_refused');
  expect(refused.message).toContain('No critical case fails');

  // No route starts a model for real users. That goes only through a released version.
  const started = await engine.POST('/api/v1/serving/servers', {
    body: { version_id: version, purpose: 'production' as 'evaluation' },
  });
  expect(started.response.status).toBe(422);
  const live = await engine.POST('/api/v1/registry/versions/{version_id}/status', {
    ...path,
    body: { status: 'live' as 'retired', reason: 'Sample', expected_revision: 1 },
  });
  expect(live.response.status).toBe(422);
  const page = await unwrap(engine.GET('/api/v1/registry/versions/{version_id}', path));
  expect([page.status, page.can_serve]).toEqual(['candidate', false]);
  expect(page.serve_reasons.join(' ')).toContain('No critical case fails');
});

test('easier rules let one pass, and its old result stays visible', async ({
  screens,
  goTo,
  engine,
}) => {
  const reason = 'Sample: ten points are close enough for this task';
  await goTo(`/evaluation/lines/${line.id}/rules`);
  await screens.getByRole('button', { name: 'Change the rules' }).click();
  const dialog = screens.getByRole('dialog');
  await dialog.getByLabel('At most this far behind the frontier model').fill('10');
  await dialog.getByLabel('Reason').fill(reason);
  await dialog.getByRole('button', { name: 'Save as a new version' }).click();
  await expect(dialog).toBeHidden();

  const gate = await gateOf(engine, found.limit.version);
  expect([gate.status, gate.policy_version]).toEqual(['passed', 2]);
  await goTo(`/evaluation/versions/${found.limit.version}`);
  await expect(screens.getByText('This version may be released.')).toBeVisible();
  await expect(screens.getByText('It did not pass with version 1 of the rules.')).toBeVisible();
  await expect(screens.getByText(reason).first()).toBeVisible();
  const before = screens
    .getByRole('grid', { name: 'Earlier results' })
    .getByRole('row')
    .filter({ hasText: 'Version 1' })
    .filter({ hasText: MARGIN });
  await expect(before.getByText('Not passed').first()).toBeVisible();

  // Easier rules do not help the one that failed a critical case.
  expect((await gateOf(engine, found.critical.version)).status).toBe('not_passed');
});

test('a changed test set takes the pass back until the next test', async ({
  screens,
  goTo,
  engine,
}) => {
  const { version } = found.good;
  await goTo(`/evaluation/test-sets/${sets.quality}`);
  await screens.getByRole('button', { name: 'Add a case' }).click();
  const dialog = screens.getByRole('dialog');
  await dialog.getByLabel('Question').fill('SAMPLE claim 2001: one hotel night. Which kind is it?');
  await dialog.getByLabel('Right answer').fill('travel');
  await dialog.getByLabel('Category').fill('travel');
  await dialog.getByLabel('Reason for the change').fill('Sample: a hotel was missing');
  await dialog.getByRole('button', { name: 'Save as a new version' }).click();
  await expect(dialog).toBeHidden();

  await goTo(`/evaluation/versions/${version}`);
  const again = 'This version passed before, and has to be tested again.';
  await expect(screens.getByText(again)).toBeVisible();
  const path = { params: { path: { version_id: version } } };
  const ask = () => unwrap(engine.POST('/api/v1/registry/versions/{version_id}/release', path));
  const refused = await approve(engine, (await ask()).id, 'Sample').catch((it) => it);
  expect(refused.code).toBe('registry.gate_refused');

  await testVersion(engine, version, sets.quality, true);
  await approve(engine, (await ask()).id, 'Sample: tested again with the new case');
  await goTo('/evaluation'); // The same address again would not load the page again.
  await goTo(`/evaluation/versions/${version}`);
  await expect(screens.getByText('This version may be released.')).toBeVisible();
  const page = await unwrap(engine.GET('/api/v1/registry/versions/{version_id}', path));
  expect(page.can_serve).toBe(true);
});
