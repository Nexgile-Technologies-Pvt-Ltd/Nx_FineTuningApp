// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { KeepAwake } from '../../preload/contract';
import type { EngineLink } from '../engine/link';
import { Background, type BackgroundParts } from './background';
import { FakeJobs, job } from './fake-jobs';
import type { Job } from './job';
import { PowerGuard } from './power';
import { JobWatcher } from './watcher';
import { duration, jobRoute, line, news, quitQuestion, short, summary } from './words';

const link: EngineLink = {
  address: () => ({ port: 9, token: 'x' }),
  state: () => ({ status: 'ready', attempt: 0 }),
  onState: () => () => {},
  retry: () => {},
};

describe('the words', () => {
  it.each([
    [job(), 'Sample: Train Claims: 42%'],
    [job({ seconds_left: 11_000 }), 'Sample: Train Claims: 42%, about 3 hours 3 minutes left'],
    [job({ done: null, total: null }), 'Sample: Train Claims: working'],
    [job({ state: 'queued' }), 'Sample: Train Claims: waiting'],
    [job({ stopping: 'pause' }), 'Sample: Train Claims: stopping'],
  ])('describe one job', (one, text) => {
    expect(line(one)).toBe(text);
    expect(summary([one])).toBe(text);
  });

  it('count several jobs', () => {
    expect(summary([job(), job({ id: '2' }), job({ id: '3', state: 'paused' })])).toBe(
      '2 jobs working',
    );
    expect(summary([job({ state: 'paused' })])).toBe('1 job paused');
    expect(summary([])).toBe('No job is working');
  });

  it.each([
    [20, 'less than a minute'],
    [60, '1 minute'],
    [3600, '1 hour'],
    [5400, '1 hour 30 minutes'],
    [90_000, '25 hours'],
  ])('say how long %d seconds are', (seconds, text) => expect(duration(seconds)).toBe(text));

  it('keep a title from a file on one short line', () => {
    expect(short(`a\n\tb${'x'.repeat(100)}`)).toHaveLength(60);
    expect(short('a\n\t b')).toBe('a b');
  });

  it('never open anything but a screen', () => {
    expect(jobRoute(job({ screen_path: '/training/runs/1' }))).toBe('/training/runs/1');
    expect(jobRoute(job({ screen_path: '//example.com' }))).toBe('/');
    expect(jobRoute(job())).toBe('/?job=job-1');
  });

  it('name the work that is lost at quitting', () => {
    const { detail } = quitQuestion(
      [job(), job({ title: 'Build an index', can_pause: false })],
      true,
    );
    expect(detail).toContain('its work is lost when the app quits: “Build an index”');
    expect(quitQuestion([job()], false).detail).not.toContain('lost');
    expect(quitQuestion([job()], false).detail).toContain('a small window');
  });

  it('tell about an end, a failure and a decision, but not about small things', () => {
    expect(news(job({ state: 'succeeded', seconds: 7500 }))).toEqual({
      title: 'Sample: Train Claims is finished',
      body: 'It took 2 hours 5 minutes.',
    });
    expect(news(job({ state: 'succeeded', seconds: 3 }))).toBeNull();
    expect(news(job({ state: 'cancelled' }))).toBeNull();
    const failed = { reason: 'The disk is full.', next_step: 'Free some space.' };
    expect(news(job({ state: 'failed', seconds: 1, ...failed }))).toEqual({
      title: 'Sample: Train Claims has failed',
      body: 'The disk is full. Free some space.',
    });
    expect(news(job({ state: 'paused', code: 'x', ...failed }))?.title).toContain('a decision');
  });
});

describe('the watcher', () => {
  it('tells about jobs that end, that wait for an answer, and that came and went', async () => {
    const engine = new FakeJobs(job(), job({ id: 'waits', state: 'paused', code: 'x' }));
    const watcher = new JobWatcher(link, engine);
    const told: string[] = [];
    watcher.listen({ onNews: ({ id, state }) => told.push(`${id} ${state}`) });
    await watcher.look();
    expect(watcher.active()).toHaveLength(2);
    expect(told).toEqual([]);

    engine.change('job-1', { state: 'failed' });
    await watcher.look();
    await watcher.look();
    expect(told).toEqual(['job-1 failed']);

    engine.jobs.set('new', job({ id: 'new' }));
    await watcher.look();
    engine.change('new', { state: 'paused' });
    await watcher.look();
    expect(told).toHaveLength(1);
    engine.change('new', { code: 'core.disk_full' });
    await watcher.look();
    await watcher.look();
    expect(told).toEqual(['job-1 failed', 'new paused']);
  });

  it('keeps the last answer while the engine is away', async () => {
    const engine = new FakeJobs(job());
    let away = false;
    const watcher = new JobWatcher(
      { ...link, address: () => (away ? null : { port: 9, token: 'x' }) },
      engine,
    );
    await watcher.look();
    away = true;
    engine.jobs.clear();
    await watcher.look();
    expect(watcher.active()).toHaveLength(1);
  });
});

function setUp(...jobs: Job[]) {
  const engine = new FakeJobs(...jobs);
  const watcher = new JobWatcher(link, engine);
  const stored: { goOn: readonly string[]; awaySince: string } = { goOn: [], awaySince: '' };
  const state = { window: true, watched: false, tray: true, answer: 0 };
  const said: string[] = [];
  const parts: BackgroundParts = {
    jobs: watcher,
    hasTray: () => state.tray,
    showBehind: (active) =>
      said.push(active === null ? 'nothing behind' : `behind: ${active.length}`),
    hasWindow: () => state.window,
    isWatched: () => state.watched,
    closeWindow: () => {
      state.window = false;
      said.push('window closed');
    },
    ask: ({ message }) => {
      said.push(`asked: ${message}`);
      return Promise.resolve(state.answer);
    },
    showWaiting: () => {
      said.push('waiting');
      return () => said.push('stays');
    },
    notify: (title) => said.push(`told: ${title}`),
    settings: {
      get: ((name: 'goOn' | 'awaySince') => stored[name]) as BackgroundParts['settings']['get'],
      set: ((name: 'goOn' | 'awaySince', value: never) => {
        stored[name] = value;
      }) as BackgroundParts['settings']['set'],
    },
  };
  return { engine, watcher, stored, state, said, background: new Background(parts) };
}

describe('when the user quits', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('asks nothing without work', async () => {
    const { background, said } = setUp(job({ state: 'paused' }));
    await expect(background.mayQuit()).resolves.toBe(true);
    expect(said).toEqual([]);
  });

  it('keeps running, and closes the window', async () => {
    const { background, said, engine } = setUp(job());
    await expect(background.mayQuit()).resolves.toBe(false);
    expect(said).toEqual(['asked: “Sample: Train Claims” is still working.', 'window closed']);
    expect(engine.calls).toEqual([]);
  });

  it('lets the work go on in the open window when a new version can wait', async () => {
    const { background, said, engine } = setUp(job());
    await expect(background.mayQuit('1.1.0')).resolves.toBe(false);
    expect(said).toEqual(['asked: “Sample: Train Claims” is still working.']);
    expect(engine.calls).toEqual([]);
  });

  it('asks only once, also when the user quits twice', async () => {
    const { background, said } = setUp(job());
    const first = background.mayQuit();
    await expect(background.mayQuit()).resolves.toBe(false);
    await first;
    expect(said.filter((text) => text.startsWith('asked'))).toHaveLength(1);
  });

  it('pauses what can go on, and lets it go on at the next start', async () => {
    const { background, state, engine, stored, watcher } = setUp(
      job(),
      job({ id: 'lost', can_pause: false }),
    );
    state.answer = 1;
    await expect(background.mayQuit()).resolves.toBe(true);
    expect(engine.calls).toEqual(['pause job-1']);
    expect(stored.goOn).toEqual(['job-1']);

    await background.goOn();
    expect(engine.calls).toEqual(['pause job-1', 'resume job-1']);
    expect(stored.goOn).toEqual([]);
    await watcher.look();
    expect(watcher.active()[0]?.state).toBe('queued');
  });

  it('stays open when a job does not pause in time', async () => {
    const { background, state, engine, said } = setUp(job());
    engine.stuck.add('job-1');
    state.answer = 1;
    const answer = background.mayQuit();
    await vi.advanceTimersByTimeAsync(181_000);
    await expect(answer).resolves.toBe(false);
    expect(said.at(-2)).toContain('is still open');
    expect(said.at(-1)).toBe('stays');
  });

  it('stops the jobs for good', async () => {
    const { background, state, engine } = setUp(job(), job({ id: 'next', state: 'queued' }));
    state.answer = 2;
    await expect(background.mayQuit()).resolves.toBe(true);
    expect(engine.calls.sort()).toEqual(['cancel job-1', 'cancel next']);
  });

  it('asks nothing when the computer shuts down, and waits only a few seconds', async () => {
    const { background, engine, said, stored } = setUp(job(), job({ id: 'slow' }));
    await vi.advanceTimersByTimeAsync(0);
    engine.stuck.add('slow');
    await background['parts'].jobs.look();
    const end = background.endNow();
    await vi.advanceTimersByTimeAsync(4100);
    await end;
    expect(stored.goOn).toEqual(['job-1', 'slow']);
    expect(said).toEqual([]);
    await expect(background.mayQuit()).resolves.toBe(true);
  });
});

describe('without a window', () => {
  it('stays while there is work, says so once, and remembers since when', async () => {
    const { background, said, stored, state } = setUp(job());
    state.window = false;
    await expect(background.windowClosed()).resolves.toBe(true);
    expect(said).toEqual(['behind: 1', 'told: Nx FineTuningApp keeps working']);
    expect(Date.parse(stored.awaySince)).toBeGreaterThan(0);
    background.windowOpened();
    await background.windowClosed();
    expect(said.filter((text) => text.startsWith('told'))).toHaveLength(1);
  });

  it('lets the app quit when nothing works', async () => {
    const { background, state } = setUp(job({ state: 'paused' }));
    state.window = false;
    await expect(background.windowClosed()).resolves.toBe(false);
  });

  it('tells about the end of a job only when the user does not look', () => {
    const { background, said, state } = setUp();
    background.jobNews(job({ state: 'failed' }));
    state.watched = true;
    background.jobNews(job({ state: 'failed' }));
    expect(said).toEqual(['told: Sample: Train Claims has failed']);
  });
});

describe('the power supply', () => {
  function guard(...jobs: Job[]) {
    const engine = new FakeJobs(...jobs);
    const watcher = new JobWatcher(link, engine);
    const state = { keep: 'plugged_in' as KeepAwake, battery: false, level: 1 as number | null };
    const said: string[] = [];
    const power = new PowerGuard({
      keepAwake: () => state.keep,
      supply: () => Promise.resolve({ onBattery: state.battery, level: state.level }),
      stayAwake: () => {
        said.push('awake');
        return () => said.push('may sleep');
      },
      jobs: () => watcher.active(),
      act: (id, action) => watcher.act(id, action),
      onLow: (paused) => said.push(`low: ${paused.length}`),
      onPluggedIn: (resumed) => said.push(`plugged in: ${resumed.length}`),
    });
    const look = async () => {
      await watcher.look();
      await power.look();
    };
    return { engine, state, said, look };
  }

  it('keeps the computer awake only while a job works and it is plugged in', async () => {
    const { engine, state, said, look } = guard(job());
    await look();
    await look();
    expect(said).toEqual(['awake']);
    state.battery = true;
    await look();
    expect(said).toEqual(['awake', 'may sleep']);
    state.keep = 'always';
    await look();
    engine.change('job-1', { state: 'succeeded' });
    await look();
    expect(said).toEqual(['awake', 'may sleep', 'awake', 'may sleep']);
    engine.change('job-1', { state: 'running' });
    state.keep = 'never';
    await look();
    expect(said).toHaveLength(4);
  });

  it('pauses once at a low level, and goes on when it is plugged in', async () => {
    const { engine, state, said, look } = guard(job(), job({ id: 'no', can_pause: false }));
    Object.assign(state, { keep: 'never', battery: true, level: 0.16 });
    await look();
    expect(engine.calls).toEqual([]);
    state.level = 0.15;
    await look();
    expect(engine.calls).toEqual(['pause job-1']);
    expect(said).toEqual(['low: 1']);

    // The user lets it go on all the same. That is their decision.
    engine.change('job-1', { state: 'running' });
    await look();
    expect(engine.calls).toHaveLength(1);

    engine.change('job-1', { state: 'paused' });
    state.battery = false;
    await look();
    expect(engine.calls).toEqual(['pause job-1', 'resume job-1']);
    expect(said).toEqual(['low: 1', 'plugged in: 1']);
  });

  it('leaves the jobs alone when the computer does not know its battery', async () => {
    const { engine, state, look } = guard(job());
    Object.assign(state, { battery: true, level: null });
    await look();
    expect(engine.calls).toEqual([]);
  });
});
