/**
 * Scenario 7: stepped rollout and rollback. Traffic moves from 10% to 50% to 100%, falls back
 * to another model when the new one fails, and returns to the previous version in one action (#210).
 */
import { once } from 'node:events';
import { type AddressInfo, createServer } from 'node:net';
import type { EngineClient, Schemas } from '../../../packages/api-client/src/index';
import {
  addTests,
  approve,
  expect,
  type Line,
  makeLine,
  testVersion,
  train,
  until,
  unwrap,
} from '../scenario_05/own-engine';
import { withEngine } from '../support/own-engine';
import { type Provider, startProvider } from './provider';
import { type Agent, type Answer, ask, count, SteadyTraffic, TASK, versionOfEach } from './traffic';

const test = withEngine(new URL('engine.py', import.meta.url), {
  'training and model server': 'the versions answer with their own name, see model_server.py',
  'the model of a provider': 'a small server on this computer gives made-up answers',
  'minimum time of a step': 'it is 0 minutes here, and 60 in the app',
});

test.describe.configure({ mode: 'serial', timeout: 180_000 });

const REASON = 'Made-up reason';
/** An open model of the made-up catalogue. The provider of the test offers it. */
const LARGE_MODEL = 'sample-open-teacher';
/** Answers that are still on their way while something changes. */
const ON_THEIR_WAY = 16;

let provider: Provider;
let line: Line;
let agent: Agent;
let rolloutId: string;
const version = { old: '', new: '' };
/** Every answer of the whole scenario, except for those that a test plans to fail. */
const all: Answer[] = [];

test.beforeAll(async () => {
  provider = await startProvider();
});
test.afterAll(async () => {
  await provider.close();
});

test('an agent gets its answers from the live version of a model line', async ({ engine, own }) => {
  line = await makeLine(engine, 'SAMPLE Stepped');
  version.old = await train(engine, line);
  version.new = await train(engine, line);
  const sets = await addTests(engine, line, { open: 80, blind: 20 });
  const release = async (version_id: string) => {
    await testVersion(engine, version_id, sets.quality, true);
    await testVersion(engine, version_id, sets.safety, false);
    const path = { params: { path: { version_id } } };
    const gate = await unwrap(engine.POST('/api/v1/registry/versions/{version_id}/release', path));
    await approve(engine, gate.id, REASON);
  };
  await release(version.old);
  await own.order('serve');
  await unwrap(
    engine.POST('/api/v1/serving/lines/{line_id}/switch', {
      params: { path: { line_id: line.id } },
      body: { version_id: version.old, allow_break: false, reason: REASON },
    }),
  );
  await until(async () => (await live(engine)) === 'v1');
  // The new version is tested against the live one, so its turn comes only now.
  await release(version.new);

  const frontier = await addProvider(engine, sets.quality);
  await activatePolicy(engine, frontier);
  agent = await addAgent(engine, frontier);
  const traffic = new SteadyTraffic(agent, 'before');
  expect(count(await traffic.more(300))).toEqual({ v1: 300 });
  all.push(...(await traffic.stop()));
});

test('traffic moves from 10% to 50%, and the shares fit the plan', async ({ engine, evidence }) => {
  const step = (percent: number, min_requests: number) => ({
    percent,
    min_requests,
    min_minutes: 0,
  });
  const start = () =>
    unwrap(
      engine.POST('/api/v1/router/rollouts', {
        body: {
          task: TASK,
          to_target_id: version.new,
          reason: REASON,
          steps: [step(10, 200), step(50, 200), step(100, 0)],
        },
      }),
    );
  // A person approves the move first. Nothing changes for the callers until then.
  const refused = await start().then(
    () => undefined,
    (error) => error,
  );
  expect(refused?.code).toBe('registry.gate_open');
  await approveAll(engine);
  rolloutId = (await start()).id;
  await until(async () => !(await rollout(engine)).is_starting);

  const first = await measure('at-10', 10);
  await unwrap(
    engine.POST('/api/v1/router/rollouts/{rollout_id}/next', {
      params: { path: { rollout_id: rolloutId } },
      body: {},
    }),
  );
  const second = await measure('at-50', 50);
  evidence.note(`Planned 10%, measured ${first.percent}% of ${first.versions.size} conversations`);
  evidence.note(
    `Planned 50%, measured ${second.percent}% of ${second.versions.size} conversations`,
  );
  // A conversation that has begun stays with its version, whatever the share is now.
  await sameAsBefore(first.versions);
  await expect
    .poll(async () => (await rollout(engine)).steps[1]?.requests, { timeout: 20_000 })
    .toBeGreaterThan(200);
  const { steps } = await rollout(engine);
  expect(steps[0]?.errors).toBe(0);
  expect(steps[1]?.errors).toBe(0);
});

test('a restart of the gateway keeps the shares and the conversations', async ({ engine, own }) => {
  const before = await measure('before-restart', 50);
  // Callers wait for answers when it ends. They get none, but that is no mistake of the new version.
  const traffic = new SteadyTraffic(agent, 'killed');
  await traffic.more(100);
  await own.order('kill gateway');
  // The gateway is away for a moment. The first answer after that comes from the model line already,
  // because the gateway waits for the keys of its models.
  let first: string | null = null;
  await until(async () => {
    first = (await ask(agent, 'is it back?')).model;
    return first !== null;
  });
  expect(['v1', 'v2']).toContain(first);
  await traffic.more(100);
  expect(count(await traffic.stop()).frontier ?? 0).toBe(0);
  await sameAsBefore(before.versions);
  await measure('after-restart', 50);
  const { percent, state, steps } = await rollout(engine);
  expect({ percent, state }).toEqual({ percent: 50, state: 'running' });
  expect(steps[1]?.errors).toBe(0);
});

test('after the last step, the new version is live', async ({ engine }) => {
  const traffic = new SteadyTraffic(agent, 'last-step');
  await traffic.more(100);
  await unwrap(
    engine.POST('/api/v1/router/rollouts/{rollout_id}/next', {
      params: { path: { rollout_id: rolloutId } },
      body: {},
    }),
  );
  await until(async () => (await rollout(engine)).state === 'finished');
  expect(await live(engine)).toBe('v2');
  await traffic.more(ON_THEIR_WAY);
  expect(count(await traffic.more(300))).toEqual({ v2: 300 });
  all.push(...(await traffic.stop()));
  expect(count(all).error ?? 0).toBe(0);
});

test('during a failure, callers get answers from the fallback', async ({ own, evidence }) => {
  const traffic = new SteadyTraffic(agent, 'failure');
  await traffic.more(100);
  await own.order('break v2');
  await traffic.more(ON_THEIR_WAY);
  const during = await traffic.more(300);
  expect(count(during), [...new Set(during.map((it) => it.error))].join(', ')).toEqual({
    frontier: 300,
  });

  // Data that may not leave the company: the fallback is skipped, and the caller is told so.
  const { received } = provider;
  const stopped = await traffic.stop();
  const quiet = provider.received;
  expect(quiet).toBeGreaterThanOrEqual(received);
  for (const stream of [false, true]) {
    const refused = await ask(agent, 'medical', { dataClass: 'medical', stream });
    expect(refused.model).toBeNull();
    // 502: the model gave no answer. 503: it is left alone for a while, after several errors.
    expect([502, 503]).toContain(refused.status);
    expect(refused.error).toMatch(/^router\.[a-z_]+$/);
    evidence.note(
      `Without an allowed fallback, the caller gets ${refused.status} ${refused.error}`,
    );
  }
  expect(provider.received).toBe(quiet);
  expect(count(stopped).error ?? 0).toBe(0);
  all.push(...stopped);
  await own.order('mend v2');
  // The gateway leaves a model alone for a while after several errors.
  let asked = 0;
  await until(async () => {
    asked += 1;
    return (await ask(agent, `mended ${asked}`)).model === 'v2';
  });
});

test('one action brings the previous version back, and no request is lost', async ({
  engine,
  own,
  evidence,
}) => {
  const traffic = new SteadyTraffic(agent, 'rollback');
  expect(count(await traffic.more(300))).toEqual({ v2: 300 });

  // A long streamed answer runs meanwhile. It ends on the version that began it.
  await own.order('slow');
  const long = ask(agent, 'long', { stream: true });
  await new Promise((done) => setTimeout(done, 500));
  const began = Date.now();
  await unwrap(
    engine.POST('/api/v1/serving/lines/{line_id}/rollback', {
      params: { path: { line_id: line.id } },
      body: { reason: REASON },
    }),
  );
  await until(async () => (await live(engine)) === 'v1');
  let longIsRunning = true;
  void long.then(() => {
    longIsRunning = false;
  });
  await new Promise((done) => setTimeout(done, 0));
  expect(longIsRunning, 'the streamed answer still runs when the old version is back').toBe(true);
  await own.order('fast');
  expect((await long).model).toBe('v2');

  let asked = 0;
  await until(async () => {
    asked += 1;
    return (await ask(agent, `is it v1? ${asked}`)).model === 'v1';
  });
  const seconds = ((Date.now() - began) / 1000).toFixed(1);
  // The engine tells the gateway at once. By itself, the gateway asks only every five seconds.
  expect(Number(seconds)).toBeLessThan(4);
  await traffic.more(ON_THEIR_WAY);
  expect(count(await traffic.more(300))).toEqual({ v1: 300 });
  all.push(...(await traffic.stop()), await long);
  expect(count(all).error ?? 0).toBe(0);
  evidence.note(`${seconds} s after the rollback, all answers came from the previous version`);
  evidence.note(
    `${all.length} requests over two steps, a failure and a rollback, ${count(all).error ?? 0} errors`,
  );
});

/** Sends 3,000 requests and compares the share of the new version with the plan. */
async function measure(name: string, planned: number) {
  const traffic = new SteadyTraffic(agent, name);
  await traffic.more(3000);
  const answers = await traffic.stop();
  all.push(...answers);
  expect(count(answers).error ?? 0).toBe(0);
  const versions = versionOfEach(answers);
  const moved = [...versions.values()].filter((model) => model === 'v2').length;
  const percent = (100 * moved) / versions.size;
  // Each conversation is drawn by itself. Chance alone stays within four standard deviations.
  const chance = 4 * Math.sqrt((planned * (100 - planned)) / versions.size);
  expect(Math.abs(percent - planned), `${percent}% of ${versions.size}`).toBeLessThan(chance);
  return { percent: Number(percent.toFixed(1)), versions };
}

/** Asks once more in 200 of these conversations, and compares who answers. */
async function sameAsBefore(versions: ReadonlyMap<string, string | null>): Promise<void> {
  const some = [...versions].slice(0, 200);
  expect(new Set(some.map(([, model]) => model))).toEqual(new Set(['v1', 'v2']));
  const now: Answer[] = [];
  for (const [conversation] of some) now.push(await ask(agent, conversation));
  all.push(...now);
  expect(now.map((it) => [it.conversation, it.model])).toEqual(some);
}

/** Approves everything that waits for a decision in the project of the line. */
async function approveAll(engine: EngineClient): Promise<void> {
  const query = { project_id: line.projectId, state: ['open' as const] };
  const { items } = await unwrap(engine.GET('/api/v1/registry/gates', { params: { query } }));
  expect(items.length).toBeGreaterThan(0);
  for (const gate of items) await approve(engine, gate.id, REASON);
}

const rollout = async (engine: EngineClient) => {
  const found = await unwrap(engine.GET('/api/v1/router/rollouts'));
  const move = found.find((it) => it.id === rolloutId);
  if (!move) throw new Error('The move is not in the list.');
  return move;
};

/** The name of the version that answers the users of the line. */
async function live(engine: EngineClient): Promise<string | undefined> {
  const found = await unwrap(
    engine.GET('/api/v1/serving/lines/{line_id}', { params: { path: { line_id: line.id } } }),
  );
  if (found.last_switch?.state === 'failed') {
    throw new Error(found.last_switch.reason ?? 'The switch failed.');
  }
  return found.live?.state === 'ready' ? found.live.name : undefined;
}

/** Adds the model of the provider, tested for this task, and returns the ID for the policy. */
async function addProvider(engine: EngineClient, test_set_id: string): Promise<string> {
  const { id: run_id } = await unwrap(
    engine.POST('/api/v1/evaluation/runs', {
      body: {
        test_set_id,
        subject: { model_id: LARGE_MODEL } as Schemas['SubjectBody'],
        include_blind: true,
      },
    }),
  );
  await until(async () => {
    const { run } = await unwrap(
      engine.GET('/api/v1/evaluation/runs/{run_id}', { params: { path: { run_id } } }),
    );
    return run.state === 'succeeded';
  });
  // As a user does in the settings. Without this, the app connects to no address.
  await unwrap(
    engine.POST('/api/v1/security/allowed-addresses', {
      body: {
        purpose: 'model_call',
        host: '127.0.0.1',
        port: provider.port,
        internal: true,
        note: 'Test',
      },
    }),
  );
  const { target } = await unwrap(
    engine.POST('/api/v1/router/targets', {
      body: {
        name: 'Made-up large model',
        kind: 'open',
        model_id: LARGE_MODEL,
        base_url: provider.url,
        upstream_model: 'frontier',
        session_only: false,
      },
    }),
  );
  return target.id;
}

/** The model line first, then the provider. Medical data never goes to the provider. */
async function activatePolicy(engine: EngineClient, frontier: string): Promise<void> {
  const policy = {
    tasks: [{ name: TASK, line_id: line.id }],
    data_classes: ['general', 'medical'],
    limits: [{ id: 'l1', name: 'Medical', when: { data_classes: ['medical'] }, kinds: ['tuned'] }],
    rules: [{ id: 'r1', name: 'Claims', models: [`line:${line.id}`, frontier], last: frontier }],
  } as unknown as Schemas['RoutingPolicy'];
  const saved = await unwrap(
    engine.PUT('/api/v1/router/policy/draft', { body: { policy, revision: null } }),
  );
  await unwrap(
    engine.POST('/api/v1/router/policy/draft/activate', {
      body: { revision: saved.draft?.draft.revision ?? 0, reason: REASON },
    }),
  );
}

async function addAgent(engine: EngineClient, model: string): Promise<Agent> {
  // Another copy of the app on this computer may use the usual port.
  const body = { port: await freePort(), network_access: false };
  await unwrap(engine.PUT('/api/v1/router/gateway', { body }));
  const made = await unwrap(
    engine.POST('/api/v1/router/agents', {
      body: { name: 'Claims agent', project_id: line.projectId, model },
    }),
  );
  const { key } = await unwrap(
    engine.POST('/api/v1/router/agents/{agent_id}/keys', {
      params: { path: { agent_id: made.agent.id } },
      body: {},
    }),
  );
  await until(async () => {
    const { state } = await unwrap(engine.GET('/api/v1/router/gateway'));
    return state === 'running';
  });
  return { address: made.agent.address, key };
}

async function freePort(): Promise<number> {
  const server = createServer().listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address() as AddressInfo;
  server.close();
  await once(server, 'close');
  return port;
}
