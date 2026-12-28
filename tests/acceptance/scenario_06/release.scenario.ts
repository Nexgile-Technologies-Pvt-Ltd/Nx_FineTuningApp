/**
 * Scenario 6: the deliberate release. A model that failed or skipped its tests cannot be released.
 * Releasing one that passed needs a reason, and a signed evidence pack is stored (#209).
 */
import { execFileSync } from 'node:child_process';
import { createHash, createPublicKey, verify } from 'node:crypto';
import { readFileSync, rmSync, writeFileSync } from 'node:fs';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import {
  addTests,
  approve,
  expect,
  type Line,
  makeLine,
  type OwnEngine,
  test,
  testVersion,
  train,
  until,
  unwrap,
} from '../scenario_05/own-engine';
import { chromium, type Page } from '../support/playwright.mjs';

test.describe.configure({ mode: 'serial', timeout: 90_000 });

let line: Line;
/** Three made-up versions. `../scenario_05/results.json` says what the second one gets wrong. */
const version = { untested: '', failed: '', passed: '' };

const pathOf = (version_id: string) => ({ params: { path: { version_id } } });
const look = (engine: EngineClient, id: string) =>
  unwrap(engine.GET('/api/v1/registry/versions/{version_id}', pathOf(id)));
const packsOf = async (engine: EngineClient, id: string) =>
  (await unwrap(engine.GET('/api/v1/registry/versions/{version_id}/evidence', pathOf(id)))).packs;
const askRelease = (engine: EngineClient, id: string) =>
  unwrap(engine.POST('/api/v1/registry/versions/{version_id}/release', pathOf(id)));
/** The code of a refusal. */
const codeOf = (work: Promise<unknown>) =>
  work.then(
    () => 'it was done',
    (error) => error.code as string,
  );

test('three versions: not tested, failed, and passed', async ({ engine }) => {
  line = await makeLine(engine, 'SAMPLE Release');
  version.untested = await train(engine, line);
  version.failed = await train(engine, line);
  version.passed = await train(engine, line);
  const sets = await addTests(engine, line, { open: 80, blind: 20 });
  for (const id of [version.failed, version.passed]) {
    await testVersion(engine, id, sets.quality, true);
    await testVersion(engine, id, sets.safety, false);
  }
});

/**
 * What a script or a person can try on each route of the parts that release models. Every attempt
 * has to fail, or to change nothing about the release.
 */
type Attempt = (engine: EngineClient, id: string, own: OwnEngine) => Promise<void>;

const ATTEMPTS: Record<string, Attempt> = {
  'POST /registry/gates/{gate_id}/decision': async (engine, id) => {
    const gate = await askRelease(engine, id);
    expect(gate.problems.length).toBeGreaterThan(0);
    expect(await codeOf(approve(engine, gate.id, 'Sample'))).toBe('registry.gate_refused');
  },
  // Without a gate nobody is asked. That holds only for a version without problems.
  'PUT /registry/projects/{project_id}/gates/{kind}': async (engine, id) => {
    const set = (is_on: boolean) =>
      unwrap(
        engine.PUT('/api/v1/registry/projects/{project_id}/gates/{kind}', {
          params: { path: { project_id: line.projectId, kind: 'promotion' } },
          body: { is_on, reason: 'Sample' },
        }),
      );
    await set(false);
    const gate = await askRelease(engine, id);
    expect(gate.state).toBe('open');
    expect(await codeOf(approve(engine, gate.id, 'Sample'))).toBe('registry.gate_refused');
    await set(true);
  },
  'POST /registry/versions/{version_id}/status': async (engine, id) => {
    for (const status of ['shadow', 'canary', 'live', 'rollback_target']) {
      const { response } = await engine.POST('/api/v1/registry/versions/{version_id}/status', {
        ...pathOf(id),
        body: { status: status as 'candidate', reason: 'Sample', expected_revision: 1 },
      });
      expect(response.status, status).toBe(422);
    }
  },
  // A signature says where the files come from, and nothing about the tests.
  'POST /registry/versions/{version_id}/sign': async (engine, id) => {
    await engine.POST('/api/v1/registry/versions/{version_id}/sign', {
      ...pathOf(id),
      body: { reason: 'Sample' },
    });
  },
  // Out of the app and in again: the copy is a new candidate without tests and without a release.
  'POST /registry/versions/{version_id}/export': async (engine, id, own) => {
    const made = await unwrap(
      engine.POST('/api/v1/registry/versions/{version_id}/export', {
        ...pathOf(id),
        body: { base: false, datasets: false, tests: false },
      }),
    );
    const file = await download(own, `/registry/exports/${made.id}/file`);
    const form = new FormData();
    form.append('file', new Blob([file]), made.file_name);
    const received = await fetch(`${own.url}/api/v1/registry/imports`, {
      method: 'POST',
      headers: { authorization: `Bearer ${own.token}` },
      body: form,
    });
    const { id: import_id } = (await received.json()) as { id: string };
    const copy = await unwrap(
      engine.POST('/api/v1/registry/imports/{import_id}', {
        params: { path: { import_id } },
        body: { line_id: line.id, note: 'Sample copy', with_datasets: false, with_tests: false },
      }),
    );
    expect((await look(engine, copy.version_id)).can_serve).toBe(false);
    await ATTEMPTS['POST /registry/versions/{version_id}/accept']?.(engine, copy.version_id, own);
    await ATTEMPTS['POST /registry/gates/{gate_id}/decision']?.(engine, copy.version_id, own);
  },
  // Accepts files from outside. The version is still a candidate then.
  'POST /registry/versions/{version_id}/accept': async (engine, id) => {
    await engine.POST('/api/v1/registry/versions/{version_id}/accept', {
      ...pathOf(id),
      body: { reason: 'Sample' },
    });
    expect((await look(engine, id)).can_serve).toBe(false);
  },
  // Ends a release. It cannot begin one: only a decision that was made can end.
  'POST /registry/decisions/{decision_id}/end': async (engine, id) => {
    expect((await look(engine, id)).decisions).toEqual([]);
  },
  'POST /serving/servers': async (engine, id) => {
    const { response } = await engine.POST('/api/v1/serving/servers', {
      body: { version_id: id, purpose: 'production' as 'evaluation' },
    });
    expect(response.status).toBe(422);
  },
  // What puts a version in front of real users asks the registry first.
  'POST /serving/lines/{line_id}/switch': async (engine, id) => {
    const move = engine.POST('/api/v1/serving/lines/{line_id}/switch', {
      params: { path: { line_id: line.id } },
      body: { version_id: id, allow_break: true, reason: 'Sample' },
    });
    expect(await codeOf(unwrap(move))).toMatch(/\.not_released$/);
  },
  'POST /serving/lines/{line_id}/rollback': async (engine) => {
    const { response } = await engine.POST('/api/v1/serving/lines/{line_id}/rollback', {
      params: { path: { line_id: line.id } },
      body: { reason: 'Sample' },
    });
    expect(response.ok).toBe(false);
  },
  // A copy at another place answers real users too. No key is asked for here, and nothing is sent.
  'POST /serving/versions/{version_id}/outside': async (engine, version_id) => {
    const place = await unwrap(
      engine.POST('/api/v1/serving/places', {
        body: {
          name: `Sample place for ${version_id}`,
          settings: {
            kind: 'bedrock',
            region: 'eu-central-1',
            bucket: 'sample-bucket',
            folder: 'nx-models',
            service_role: 'arn:aws:iam::123456789012:role/Sample',
            profile: 'sample',
          },
        },
      }),
    );
    const refused = await unwrap(
      engine.POST('/api/v1/serving/versions/{version_id}/outside', {
        ...pathOf(version_id),
        body: { place_id: place.id, cost_is_fine: true },
      }),
    ).catch((error) => error);
    expect(refused.code).toBe('serving.place_refused');
    expect(refused.message).toContain('is not released');
    expect((await unwrap(engine.GET('/api/v1/serving/outside', {}))).items).toEqual([]);
  },
  // Lets a version answer again that was held back, but only when it was released before.
  'POST /registry/versions/{version_id}/hold': async (engine, id) => {
    for (const is_held of [true, false])
      await engine.POST('/api/v1/registry/versions/{version_id}/hold', {
        ...pathOf(id),
        body: { is_held, reason: 'Sample' },
      });
  },
  // Rules that send a task to the model line. No version of it is live, so nobody gets the request.
  'POST /router/policy/draft/activate': async (engine) => {
    const agent_id = await agentFor(engine);
    const revision = await draftFor(engine);
    const activate = () =>
      engine.POST('/api/v1/router/policy/draft/activate', {
        body: { revision, reason: 'Sample' },
      });
    // A person decides about new rules too (REG-4). A yes to them releases no version.
    let { response } = await activate();
    if (response.status === 409) {
      const open = { project_id: line.projectId, state: ['open' as const] };
      const gates = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query: open } }));
      const asked = gates.items.filter((gate) => gate.kind === 'routing');
      expect(asked).toHaveLength(1);
      await approve(engine, asked[0]?.id ?? '', 'Sample');
      ({ response } = await activate());
    }
    const asked = await unwrap(
      engine.POST('/api/v1/router/policy/try', {
        body: { agent_id, task: 'Sample claims' } as Schemas['RouteTrial'],
      }),
    );
    expect(response.ok).toBe(true);
    expect(asked.target_id).toBeNull();
    expect(asked.candidates.map((one) => one.reason_code)).toEqual(['router.not_running']);
  },
  // Goes back to earlier rules. It goes through the same questions as new ones.
  'POST /router/policy/return': async (engine) => {
    const { response } = await engine.POST('/api/v1/router/policy/return', {
      body: { version_id: 'not-there', reason: 'Sample' },
    });
    expect(response.status).toBe(404);
  },
  // The rule for a refreshed model: whatever passes everything may go live without a question.
  'PUT /monitoring/lines/{line_id}/refresh/goes-live-alone': async (engine, id) => {
    const set = (is_on: boolean) =>
      engine.PUT('/api/v1/monitoring/lines/{line_id}/refresh/goes-live-alone', {
        params: { path: { line_id: line.id } },
        body: { is_on, reason: 'Sample' },
      });
    expect((await set(true)).response.status).toBe(200);
    expect((await look(engine, id)).can_serve).toBe(false);
    expect((await set(false)).response.status).toBe(200);
  },
  'POST /router/rollouts': async (engine) => {
    const move = engine.POST('/api/v1/router/rollouts', {
      body: { task: 'Sample claims', to_target_id: `line:${line.id}`, reason: 'Sample' },
    });
    // The router does not even offer a model line without a live version.
    expect(await codeOf(unwrap(move))).toBe('router.not_found');
  },
};

/** Each decides about something that cannot be there without a release, or about something else. */
const NO_WAY_TO_A_RELEASE = [
  // Part of a move that began. None can begin here, see `POST /router/rollouts`.
  ...['next', 'hold', 'back', 'seen'].map((step) => `POST /router/rollouts/{rollout_id}/${step}`),
  // The app stepped back from a live version, and somebody has looked at it.
  'POST /monitoring/step-backs/{step_back_id}/close',
  // A yes to one call of a coding agent. No call that is open to agents decides about a gate.
  'POST /api/errands/{errand_id}/answer',
  // A person asked that their data is deleted.
  ...['decide', 'lines/{line_id}', 'accept-risk', 'end-with-rest'].map(
    (step) => `POST /monitoring/removals/{removal_id}/${step}`,
  ),
  // Limits of a line that is live, or its end.
  'PUT /serving/lines/{line_id}/guardrails',
  'PUT /serving/lines/{line_id}/scaling',
  'POST /serving/lines/{line_id}/take-down',
  // A copy that is at another place. No version gets there without a release, see above.
  'POST /serving/outside/{copy_id}/{action}',
  'DELETE /serving/outside/{copy_id}',
  // A model answers too, and nobody gets its answers.
  'POST /router/shadows',
  'POST /router/shadows/{shadow_id}/stop',
  // A model that chooses between the models of the rules. Only what is running can be chosen.
  'POST /router/router-models/{learned_id}/on',
  'POST /router/router-models/{learned_id}/off',
  // Whether pairs are written, although a test says that it is not worth it.
  'POST /distill/runs/{run_id}/overrule',
  'POST /distill/overrides/{override_id}/end',
  // Who may read the rows of a dataset, and who may ask a model that is live.
  'POST /datasets/versions/{version_id}/shared-review/permits',
  'POST /datasets/versions/{version_id}/audience/overrides',
  'POST /datasets/audience/overrides/{override_id}/end',
];

test('without passed tests there is no release on any route', async ({ engine, own }) => {
  // A route that is new here could be a new way to a release. Then add an attempt above.
  const approving = own.approving
    .map((route) => route.replace('/api/v1', ''))
    .filter((route) => !route.includes('/fit/'));
  const known = Object.keys(ATTEMPTS).concat(NO_WAY_TO_A_RELEASE);
  expect(approving.filter((route) => !known.includes(route))).toEqual([]);

  for (const id of [version.untested, version.failed]) {
    for (const [route, attempt] of Object.entries(ATTEMPTS)) {
      await test.step(route, () => attempt(engine, id, own));
      const { status, can_serve } = await look(engine, id);
      expect([status, can_serve], route).toEqual(['candidate', false]);
      expect(await packsOf(engine, id), route).toEqual([]);
    }
  }
});

test('without a reason there is no release', async ({ screens, goTo, engine }) => {
  const gate = await askRelease(engine, version.passed);
  for (const reason of ['', '   ']) {
    const refused = await approve(engine, gate.id, reason).catch((error) => error);
    expect(refused.message, `“${reason}”`).toContain('reason');
  }
  await goTo(`/registry/gates/${gate.id}`);
  await screens.getByRole('radio', { name: 'Approve', exact: true }).check();
  await screens.getByRole('button', { name: 'Save the decision' }).click();
  await expect(screens.getByText('Write a reason.')).toBeVisible();
  expect((await look(engine, version.passed)).can_serve).toBe(false);
});

test('a full disk stops the release', async ({ screens, goTo, engine, own, evidence }) => {
  evidence.standIn('full disk', 'the engine gets the error of the system for a full disk');
  const gate = await askRelease(engine, version.passed);
  writeFileSync(own.full_disk, '');
  await goTo('/registry');
  await goTo(`/registry/gates/${gate.id}`);
  await decide(screens, 'Sample: all tests passed');
  await expect(screens.getByText(/this step was not saved/)).toBeVisible();
  rmSync(own.full_disk);

  const after = await unwrap(
    engine.GET('/api/v1/registry/gates/{gate_id}', { params: { path: { gate_id: gate.id } } }),
  );
  expect(after.state).toBe('open');
  expect((await look(engine, version.passed)).can_serve).toBe(false);
  expect(await packsOf(engine, version.passed)).toEqual([]);
});

test('evidence that changes while the page is open has to be looked at again', async ({
  screens,
  goTo,
  engine,
}) => {
  await goTo(`/registry/versions/${version.passed}`);
  await screens.getByRole('button', { name: 'Look at the evidence and decide' }).click();
  await expect(screens.getByRole('heading', { name: 'Your decision' })).toBeVisible();

  // Meanwhile, somebody changes the rules for a release. The version still passes.
  const path = { params: { path: { line_id: line.id } } };
  const { current } = await unwrap(
    engine.GET('/api/v1/evaluation/lines/{line_id}/release-rules', path),
  );
  await unwrap(
    engine.PUT('/api/v1/evaluation/lines/{line_id}/release-rules', {
      ...path,
      body: {
        base_version: current.number,
        reason: 'Sample: a little stricter',
        policy: { ...current.policy, floor: 0.81 },
      },
    }),
  );
  await decide(screens, 'Sample: all tests passed');
  const changed = 'Something on this page changed, so nothing was decided';
  await expect(screens.getByText(changed)).toBeVisible();
  await expect(screens.getByText('with version 2 of the rules')).toBeVisible();
  expect((await look(engine, version.passed)).can_serve).toBe(false);

  await decide(screens, 'Sample: I have looked at the new rules');
  await expect(screens.getByRole('heading', { name: 'The decision', exact: true })).toBeVisible();
  const released = await look(engine, version.passed);
  expect(released.can_serve).toBe(true);
  expect(released.decisions[0]?.reason).toBe('Sample: I have looked at the new rules');
});

test('the evidence pack can be checked on another computer, and a changed one fails', async ({
  engine,
  own,
  evidence,
}, info) => {
  const [pack, ...others] = await packsOf(engine, version.passed);
  if (!pack) throw new Error('The release stored no evidence pack.');
  expect(others).toEqual([]);
  expect(pack.missing).toEqual([]);
  const data = await download(own, `/registry/evidence/${pack.id}/file`);
  const content = read(data, info.outputPath('released'));
  expect(content.decision.reason).toBe('Sample: I have looked at the new rules');
  expect(content.decision.override_by).toBeNull();
  expect(content.tests?.gate.status).toBe('passed');

  const changes: Record<string, Buffer> = {
    'first byte': withChange(data, 0),
    'in the middle': withChange(data, Math.floor(data.length / 2)),
    'in the signature': withChange(data, data.length - 1),
    'one byte more': Buffer.concat([data, Buffer.from('0')]),
    'the end is missing': data.subarray(0, data.length - 300),
  };

  // With nothing of ours: only the rules of docs/decisions/E17.4.md and the library of Node.
  expect(signatureHolds(data)).toBe(true);
  for (const [what, changed] of Object.entries(changes)) {
    expect(signatureHolds(changed), what).toBe(false);
  }

  // With the check page of the app, in a browser that knows no app and has no network.
  if (process.env.NX_E2E_WINDOW === '1') {
    evidence.note('The check page runs in a browser, so it is part of the run without --window');
    return;
  }
  const page = info.outputPath('check-evidence.html');
  writeFileSync(page, await download(own, '/registry/evidence/check-page'));
  const browser = await chromium.launch({
    ...(process.env.NX_CHROMIUM ? { executablePath: process.env.NX_CHROMIUM } : {}),
  });
  try {
    const elsewhere = await (await browser.newContext({ offline: true })).newPage();
    await elsewhere.goto(`file://${encodeURI(page.replaceAll('\\', '/'))}`);
    const check = async (buffer: Buffer) => {
      const file = { name: 'pack.zip', mimeType: 'application/zip', buffer };
      await elsewhere.getByLabel('Evidence pack, or its notes').setInputFiles(file);
      return elsewhere.locator('#result');
    };
    await elsewhere.getByLabel('Key that you expect').fill(pack.fingerprint);
    await expect(await check(data)).toContainText('This evidence pack is exactly as signed');
    await expect(await check(data)).toContainText('The key is the one that you expect.');
    for (const [what, changed] of Object.entries(changes)) {
      await expect(await check(changed), what).toContainText(
        'This is not the file that was signed',
      );
      await expect(await check(data), what).toContainText('exactly as signed');
    }
    await elsewhere.getByLabel('Key that you expect').fill('0'.repeat(64));
    await expect(await check(data)).toContainText('It was signed with another key');
  } finally {
    await browser.close();
  }
});

test('an exception is in the evidence pack, ends, and does not count again', async ({
  engine,
  own,
}, info) => {
  const id = version.failed;
  const gate = await askRelease(engine, id);
  const allow = (reason: string, approver_name: string, ends_at: Date) =>
    unwrap(
      engine.POST('/api/v1/registry/gates/{gate_id}/decision', {
        params: { path: { gate_id: gate.id } },
        body: {
          seen: gate.seen,
          approve: true,
          reason,
          override: { approver_name, ends_at: ends_at.toISOString() },
        },
      }),
    );
  const soon = (seconds: number) => new Date(Date.now() + seconds * 1000);
  // It needs a reason, a name and an end.
  expect(await codeOf(allow('', 'Sample Approver', soon(60)))).toBe('core.invalid_request');
  expect(await codeOf(allow('Sample', '', soon(60)))).toBe('core.invalid_request');
  expect(await codeOf(allow('Sample', 'Sample Approver', soon(-60)))).not.toBe('it was done');
  expect(await codeOf(allow('Sample', 'Sample Approver', soon(365 * 24 * 3600)))).not.toBe(
    'it was done',
  );
  expect((await look(engine, id)).can_serve).toBe(false);

  const end = soon(6);
  await allow('Sample: needed for one day', 'Sample Approver', end);
  expect((await look(engine, id)).can_serve).toBe(true);
  const [pack] = await packsOf(engine, id);
  const file = await download(own, `/registry/evidence/${pack?.id}/file`);
  const { decision } = read(file, info.outputPath('exception'));
  expect(decision).toMatchObject({
    override_by: 'Sample Approver',
    reason: 'Sample: needed for one day',
  });
  expect(new Date(decision.override_ends_at ?? 0).getTime()).toBe(end.getTime());
  expect(decision.problems.map((problem) => problem.reason).join()).toContain(
    'No critical case fails',
  );

  // It holds for this version only, and only until its end.
  expect((await look(engine, version.untested)).can_serve).toBe(false);
  await until(async () => !(await look(engine, id)).can_serve);
  expect(Date.now()).toBeGreaterThanOrEqual(end.getTime());

  // The next release is a new question with the same problems.
  const next = await askRelease(engine, id);
  expect(next.id).not.toBe(gate.id);
  expect(next.problems.length).toBeGreaterThan(0);
  expect(await codeOf(approve(engine, next.id, 'Sample'))).toBe('registry.gate_refused');
  expect(await packsOf(engine, id)).toHaveLength(1);
});

async function decide(screens: Page, reason: string): Promise<void> {
  await screens.getByRole('radio', { name: 'Approve', exact: true }).check();
  await screens.getByLabel('Reason').fill(reason);
  await screens.getByRole('button', { name: 'Save the decision' }).click();
}

async function agentFor(engine: EngineClient): Promise<string> {
  const { agent } = await unwrap(
    engine.POST('/api/v1/router/agents', {
      body: {
        name: `Sample agent ${Math.random()}`,
        project_id: line.projectId,
        model: `line:${line.id}`,
      },
    }),
  );
  return agent.id;
}

async function draftFor(engine: EngineClient): Promise<number> {
  const { draft } = await unwrap(engine.GET('/api/v1/router/policy'));
  const saved = await unwrap(
    engine.PUT('/api/v1/router/policy/draft', {
      body: {
        policy: {
          tasks: [{ name: 'Sample claims', line_id: line.id }],
          rules: [{ id: 'r1', name: 'Claims', models: [`line:${line.id}`] }],
        } as unknown as Schemas['RoutingPolicy'],
        revision: draft?.draft.revision ?? null,
      },
    }),
  );
  return saved.draft?.draft.revision ?? 0;
}

async function download(own: OwnEngine, path: string): Promise<Buffer<ArrayBuffer>> {
  const answer = await fetch(`${own.url}/api/v1${path}`, {
    headers: { authorization: `Bearer ${own.token}` },
  });
  if (!answer.ok) throw new Error(`${path}: ${await answer.text()}`);
  return Buffer.from(await answer.arrayBuffer());
}

interface Pack {
  decision: {
    reason: string;
    override_by: string | null;
    override_ends_at: string | null;
    problems: { reason: string }[];
  };
  tests: { gate: { status: string } } | null;
}

/** Unpacks an evidence pack, as an auditor does. */
function read(data: Buffer, folder: string): Pack {
  writeFileSync(`${folder}.zip`, data);
  execFileSync('python', ['-m', 'zipfile', '-e', `${folder}.zip`, folder]);
  return JSON.parse(readFileSync(`${folder}/evidence.json`, 'utf8')) as Pack;
}

function withChange(data: Buffer, place: number): Buffer {
  const changed = Buffer.from(data);
  changed[place] = (changed[place] ?? 0) ^ 1;
  return changed;
}

function signatureHolds(data: Buffer): boolean {
  const found = /(nx\.evidence-pack\/v1) ([0-9a-f]{64}) ([0-9a-f]{128})$/.exec(
    data.subarray(-256).toString('latin1'),
  );
  if (!found) return false;
  const [comment, purpose, key, signature] = found as unknown as [string, string, string, string];
  const digest = createHash('sha256').update(data.subarray(0, -comment.length)).digest('hex');
  const publicKey = createPublicKey({
    key: Buffer.from(`302a300506032b6570032100${key}`, 'hex'),
    format: 'der',
    type: 'spki',
  });
  const message = Buffer.from(`${purpose}\n${digest}`);
  return verify(null, message, publicKey, Buffer.from(signature, 'hex'));
}
