/**
 * Scenario 7: stepped rollout and rollback. Traffic moves from 10% to 50% to 100%, falls back
 * when a model fails, and returns to the previous version in one action (#210).
 */
import type { EngineClient } from '../../../packages/api-client/src/index';
import { expect, test, unwrap } from '../support/app';
import type { Evidence } from '../support/evidence';
import { type StandInModel, startModel } from './models';
import { type Agent, ask, count, SteadyTraffic } from './traffic';

test.describe.configure({ mode: 'serial' });

let before: StandInModel;
let after: StandInModel;
let agent: Agent;
let agentId: string;
let targets: { before: string; after: string };

test.beforeAll(async () => {
  before = await startModel('before');
  after = await startModel('after');
});
test.afterAll(async () => {
  await Promise.all([before.close(), after.close()]);
});

test('an agent reaches a model through one address', async ({ engine, evidence }) => {
  await needsGateway(engine, evidence);
  evidence.standIn('model servers', 'two small servers on this computer give made-up answers');
  // The licence check is real, so the stand-ins are listed under a model that permits this use.
  const models = await unwrap(
    engine.GET('/api/v1/catalogue/models', {
      params: { query: { licence: ['Apache-2.0'], use: ['chat'] } },
    }),
  );
  const model = models.items[0];
  if (!model) throw new Error('the catalogue has no chat model under Apache-2.0');
  const add = async (server: StandInModel) => {
    // As a user does in the settings. Without this, the app connects to no address.
    const port = Number(new URL(server.url).port);
    await unwrap(
      engine.POST('/api/v1/security/allowed-addresses', {
        body: { purpose: 'model_call', host: '127.0.0.1', port, internal: true, note: 'Test' },
      }),
    );
    const { target } = await unwrap(
      engine.POST('/api/v1/router/targets', {
        body: {
          name: `Made-up model “${server.name}”`,
          kind: 'open',
          model_id: model.id,
          base_url: server.url,
          upstream_model: server.name,
          session_only: false,
        },
      }),
    );
    return target.id;
  };
  targets = { before: await add(before), after: await add(after) };
  const project = await unwrap(
    engine.POST('/api/v1/projects', {
      body: { name: 'Scenario 7', business_unit: 'Made-up claims', owner_name: 'Made-up owner' },
    }),
  );
  const made = await unwrap(
    engine.POST('/api/v1/router/agents', {
      body: { name: 'Claims agent', project_id: project.id, model: targets.before },
    }),
  );
  expect(made.model_problem).toBeNull();
  agentId = made.agent.id;
  const issued = await unwrap(
    engine.POST('/api/v1/router/agents/{agent_id}/keys', {
      params: { path: { agent_id: agentId } },
      body: {},
    }),
  );
  agent = { address: made.agent.address, key: issued.key };
  await gatewayRuns(engine);
  expect(await ask(agent, 'first')).toMatchObject({ model: 'before', error: null });
  expect(await ask(agent, 'first', { stream: true })).toMatchObject({
    model: 'before',
    error: null,
  });
});

test('one action moves all requests, and none is lost', async ({ engine, evidence }) => {
  await needsGateway(engine, evidence);
  evidence.standIn('model servers', 'two small servers on this computer give made-up answers');
  const traffic = new SteadyTraffic(agent);
  expect(count(await traffic.more(300))).toEqual({ before: 300 });

  // A long streamed answer runs while the model changes. It ends on the model that began it.
  before.pieceEvery = 300;
  const long = ask(agent, 'long', { stream: true });
  await expect.poll(() => before.received).toBeGreaterThan(300);
  before.pieceEvery = 0;

  const change = (model: string) =>
    unwrap(
      engine.PUT('/api/v1/router/agents/{agent_id}', {
        params: { path: { agent_id: agentId } },
        body: { name: 'Claims agent', model },
      }),
    );
  await change(targets.after);
  await traffic.more(16); // those that were on their way
  expect(count(await traffic.more(300))).toEqual({ after: 300 });
  expect((await long).model).toBe('before');

  await change(targets.before);
  await traffic.more(16);
  expect(count(await traffic.more(300))).toEqual({ before: 300 });

  const all = await traffic.stop();
  expect(count(all).error ?? 0).toBe(0);
  evidence.note(`${all.length} requests, 0 errors, over two changes of the model of an agent`);
});

test('traffic moves from 10% to 50% to 100%, and back in one action', async ({ evidence }) => {
  evidence.notRun('moving traffic in steps is not built yet (#174)');
});

test('during a failure, callers get answers from the fallback', async ({ evidence }) => {
  evidence.notRun('the fallback is not built yet (#175)');
});

test('a rollback of a model line loses no request', async ({ evidence }) => {
  evidence.notRun('switching the version of a model line is not built yet (#139)');
});

test('a restart of the gateway keeps the shares and the conversations', async ({ evidence }) => {
  evidence.notRun('moving traffic in steps is not built yet (#174)');
});

async function needsGateway(engine: EngineClient, evidence: Evidence): Promise<void> {
  const { modules } = await unwrap(engine.GET('/api/v1/core/status'));
  const off = ['router', 'security'].filter(
    (name) => modules.find((it) => it.name === name)?.source !== 'real',
  );
  evidence.notRun(`${off.join(' and ')}: still switched off`, off.length > 0);
}

async function gatewayRuns(engine: EngineClient): Promise<void> {
  await expect
    .poll(async () => (await unwrap(engine.GET('/api/v1/router/gateway'))).state, {
      timeout: 20_000,
    })
    .toBe('running');
}
