// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ApiRequest } from '../../preload/contract';
import type { EngineLink } from '../engine/link';
import { Background, type BackgroundParts } from './background';
import { answer, FakeJobs, job } from './fake-jobs';
import type { Job } from './job';
import { TrainingWork } from './training';
import { JobWatcher } from './watcher';

const link: EngineLink = {
  address: () => ({ port: 9, token: 'x' }),
  state: () => ({ status: 'ready', attempt: 0 }),
  onState: () => () => {},
  retry: () => {},
};

interface MadeUpRun {
  state: Job['state'];
  code?: string;
  reason?: string;
  launch?: string;
  search?: string;
}

/** Plays the queue of one GPU: when the run at work stops, the next one starts, like in `compute`. */
class FakeEngine extends FakeJobs {
  readonly runs = new Map<string, MadeUpRun>();
  search: Job['state'] = 'running';
  away = false;
  progress = { step: 21, total_steps: 50, seconds: 70, seconds_left: 90 };

  private startNext(): void {
    const all = [...this.runs.values()];
    if (all.some((run) => run.state === 'running')) return;
    const next = all.find((run) => run.state === 'queued');
    if (next) next.state = 'running';
  }

  override request(request: ApiRequest) {
    const { method = 'GET', path } = request;
    if (this.away) return answer(503, {});
    if (path === '/api/v1/desktop/training-at-work')
      return answer(200, {
        runs: [...this.runs]
          .filter(([, run]) => run.state === 'running')
          .map(([run_id]) => ({ run_id, ...this.progress })),
      });
    const [, kind, id = '', action] =
      /^\/api\/v1\/(?:training|desktop)\/([\w-]+)\/([^/]+)(?:\/(\w+))?$/.exec(path) ?? [];
    if (!kind) return super.request(request);
    if (method === 'POST') this.calls.push(`${action} ${kind} ${id}`);
    if (kind === 'launches') {
      const runs = [...this.runs].filter(([, run]) => run.launch === id);
      return runs.length > 0
        ? answer(200, { runs: runs.map(([one]) => this.view(one)) })
        : answer(404, {});
    }
    if (kind === 'searches') {
      if (action === 'pause') this.search = 'paused';
      return answer(200, {
        id,
        name: 'Claims',
        state: this.search,
        trials: 3,
        most_trials: 12,
        used_seconds: 600,
        code: null,
      });
    }
    const run = this.runs.get(id);
    if (!run) return answer(404, {});
    // `Training.pause` refuses a run that waits.
    if (action === 'pause' && kind === 'runs' && run.state !== 'running') return answer(409, {});
    if (action === 'pause') run.state = 'paused';
    if (action === 'cancel') run.state = 'cancelled';
    if (action === 'resume') run.state = 'queued';
    this.startNext();
    return answer(200, this.view(id));
  }

  private view(id: string) {
    const { state, code = null, reason = null, launch = null, search = null } = this.runs.get(id)!;
    return {
      id,
      name: `Claims: ${id}`,
      state,
      code,
      reason,
      next_step: null,
      launch_id: launch,
      search_id: search,
      loading: null,
      started_at: '2026-12-25T09:00:00Z',
      ended_at: '2026-12-25T10:00:00Z',
    };
  }
}

function setUp(runs: Record<string, MadeUpRun>, ...jobs: Job[]) {
  const engine = new FakeEngine(...jobs);
  for (const [id, run] of Object.entries(runs)) engine.runs.set(id, run);
  const work = new TrainingWork(async (method, path) => {
    const { status, body } = await engine.request({ method, path });
    return { status, value: JSON.parse(new TextDecoder().decode(body)) };
  });
  const states = async () => (await work.look(true)).active.map((one) => `${one.id} ${one.state}`);
  return { engine, work, states };
}

const three = (): Record<string, MadeUpRun> => ({
  a: { state: 'running', launch: 'L' },
  b: { state: 'queued', launch: 'L' },
  c: { state: 'queued', launch: 'L' },
});

describe('training runs', () => {
  it('are found from the one at work, together with those that wait behind it', async () => {
    const { work, states } = setUp(three());
    await expect(states()).resolves.toEqual(['run:a running', 'run:b queued', 'run:c queued']);
    const [first, second] = (await work.look(false)).active;
    expect(first).toMatchObject({
      title: 'Train Claims: a',
      screen_path: '/training/runs/a',
      done: '21',
      total: '50',
      seconds: 70,
      seconds_left: 90,
    });
    expect(second).toMatchObject({ done: null, total: null, seconds_left: null });
  });

  it('are found when they start later, but not at each change of another job', async () => {
    const { engine, work, states } = setUp({});
    await expect(states()).resolves.toEqual([]);
    engine.runs.set('new', { state: 'running' });
    expect((await work.look(false)).active).toEqual([]);
    await expect(states()).resolves.toEqual(['run:new running']);
  });

  it('are told about once when they end or need money, and not when they ended long ago', async () => {
    const { engine, work } = setUp({ ...three(), old: { state: 'failed', launch: 'L' } });
    expect((await work.look(true)).news).toEqual([]);
    engine.runs.set('a', { state: 'failed', reason: 'The disk is full.', launch: 'L' });
    engine.runs.set('b', { state: 'paused', code: 'budget', launch: 'L' });
    engine.runs.set('c', { state: 'succeeded', launch: 'L' });
    const { news } = await work.look(true);
    expect(news.map((one) => one.id)).toEqual(['run:a', 'run:b', 'run:c']);
    // The first one had a worker when the app looked last, and the third one never.
    expect(news.map((one) => one.seconds)).toEqual([70, 3600, 3600]);
    expect((await work.look(true)).news).toEqual([]);
  });

  it('of a search count as one job', async () => {
    const { engine, work, states } = setUp({ t: { state: 'running', search: 'S' } });
    await expect(states()).resolves.toEqual(['search:S running']);
    engine.runs.clear(); // between two trials
    await expect(states()).resolves.toEqual(['search:S running']);
    await work.act('search:S', 'pause');
    expect(engine.calls).toEqual(['pause searches S']);
    await expect(states()).resolves.toEqual(['search:S paused']);
  });

  it('stay while the engine is away, and go with their workspace', async () => {
    const { engine, work, states } = setUp(three());
    await states();
    engine.away = true;
    await expect(states()).resolves.toHaveLength(3);
    engine.away = false;
    engine.runs.clear();
    await expect(states()).resolves.toEqual([]);
  });
});

describe('when the user quits during training', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  function quit(engine: FakeEngine, button: number, goOn: readonly string[] = []) {
    const stored = { goOn };
    const asked: string[] = [];
    const watcher = new JobWatcher(link, engine);
    const background = new Background({
      jobs: watcher,
      hasTray: () => true,
      showBehind: () => {},
      hasWindow: () => false,
      isWatched: () => false,
      closeWindow: () => {},
      ask: ({ message }) => {
        asked.push(message);
        return Promise.resolve(button);
      },
      showWaiting: () => () => {},
      notify: () => {},
      settings: {
        get: (() => stored.goOn) as unknown as BackgroundParts['settings']['get'],
        set: ((_: string, value: readonly string[]) => {
          stored.goOn = value;
        }) as BackgroundParts['settings']['set'],
      },
    });
    return { background, stored, asked, watcher };
  }

  it('keeps working without a window, also when the run has just begun', async () => {
    const { engine } = setUp({});
    const { background, watcher } = quit(engine, 0);
    await watcher.look();
    engine.runs.set('new', { state: 'running' });
    await expect(background.windowClosed()).resolves.toBe(true);
  });

  it('remembers what ended without a window until the user has seen it', async () => {
    const { engine } = setUp(three());
    const { background, watcher } = quit(engine, 0);
    watcher.listen({ onNews: (one) => background.jobNews(one) });
    await background.windowClosed();
    engine.runs.set('a', { state: 'failed', reason: 'Too large.', launch: 'L' });
    engine.runs.set('b', { state: 'cancelled', launch: 'L' });
    await watcher.look();
    expect(background.endedRuns).toEqual([
      expect.objectContaining({ id: 'run:a', state: 'failed', reason: 'Too large.' }),
    ]);
    background.windowOpened();
    expect(background.endedRuns).toHaveLength(1);
    background.seen();
    expect(background.endedRuns).toEqual([]);
  });

  it('does not wait for an engine that hangs', async () => {
    const { engine } = setUp({});
    engine.request = () => new Promise(() => {});
    const closed = quit(engine, 0).background.windowClosed();
    await vi.advanceTimersByTimeAsync(3000);
    await expect(closed).resolves.toBe(false);
  });

  it('pauses those that wait first, and lets all go on at the next start', async () => {
    const { engine } = setUp(three(), job());
    const first = quit(engine, 1);
    await expect(first.background.mayQuit()).resolves.toBe(true);
    expect(first.asked).toEqual(['4 jobs are still working.']);
    expect(engine.calls).toEqual([
      'pause training-waiting b',
      'pause training-waiting c',
      'pause job-1',
      'pause runs a',
    ]);
    expect([...engine.runs.values()].map((run) => run.state)).toEqual(Array(3).fill('paused'));

    // Nothing is at work after the start, so the app has to remember them.
    engine.calls.length = 0;
    const next = quit(engine, 0, first.stored.goOn);
    await next.background.goOn();
    expect(engine.calls).toEqual([
      'resume job-1',
      'resume runs a',
      'resume runs b',
      'resume runs c',
    ]);
    expect(next.stored.goOn).toEqual([]);
    expect(next.watcher.active().map((one) => one.state)).toContain('running');
  });

  it('starts none of those that wait when it stops all', async () => {
    const { engine } = setUp(three());
    await expect(quit(engine, 2).background.mayQuit()).resolves.toBe(true);
    expect(engine.calls.at(-1)).toBe('cancel runs a');
    expect([...engine.runs.values()].map((run) => run.state)).toEqual(Array(3).fill('cancelled'));
  });
});
