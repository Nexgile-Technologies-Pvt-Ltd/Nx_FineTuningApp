// @vitest-environment node
import { beforeEach, describe, expect, test, vi } from 'vitest';

import type { ApiRequest, ApiResponse, Problem, ServersState } from '../../preload/contract';
import type { EngineClient } from '../engine/client';
import { onServer, TeamServers } from './servers';

const ONE = '0190a000-0000-7000-8000-000000000001';
const TWO = '0190a000-0000-7000-8000-000000000002';
const ADDRESS = 'https://nx.example.com';
const OVER: Problem = {
  status: 401,
  code: 'desktop.server_signed_out',
  detail: 'You are not signed in.',
  next_step: 'Sign in again.',
};

/** Plays the engine: answers by method and path, and remembers what it was asked. */
class PlayedEngine {
  readonly asked: ApiRequest[] = [];
  readonly answers = new Map<string, unknown>();
  servers = [listed(ONE), listed(TWO, { name: 'Other team', is_signed_in: false })];

  async request(request: ApiRequest): Promise<ApiResponse> {
    this.asked.push(request);
    const path = request.path.replace('/api/v1/desktop/team-servers', '');
    const key = `${request.method ?? 'GET'} ${path}`;
    const known = this.answers.get(key);
    const body = known ?? (key === 'GET ' ? { items: this.servers } : null);
    const status = (body as { status?: number } | null)?.status ?? 200;
    const ok = status < 400;
    return { status, ok, headers: {}, body: new TextEncoder().encode(JSON.stringify(body)) };
  }

  bodies(end: string): unknown[] {
    return this.asked.filter((one) => one.path.endsWith(end)).map((one) => one.json);
  }
}

function listed(id: string, change: object = {}) {
  return {
    id,
    name: 'Sample team',
    address: ADDRESS,
    version: '0.1.0',
    sign_in: 'people',
    is_signed_in: true,
    person: 'Ana Diaz',
    person_id: 'ana',
    ends_at: '2026-01-01T10:00:00Z',
    is_managed: false,
    ...change,
  };
}

let engine: PlayedEngine;
let servers: TeamServers;
let chosen: string | null;
let now: number;
const states: ServersState[] = [];
const openExternal = vi.fn(async (_url: string) => {});
const startAgain = vi.fn((_route: string) => {});
const toFront = vi.fn();

beforeEach(async () => {
  for (const mock of [openExternal, startAgain, toFront]) mock.mockReset();
  states.length = 0;
  now = 0;
  chosen = ONE;
  engine = new PlayedEngine();
  engine.answers.set(`GET /${ONE}/logins`, {
    address: ADDRESS,
    version: '0.1.0',
    sign_in: 'people',
    logins: [{ id: 'sample', name: 'Sample login' }],
    needs_setup: false,
  });
  engine.answers.set(`POST /${ONE}/sign-in`, { url: `${ADDRESS}/start`, state: 'made-up-state' });
  engine.answers.set(`POST /${ONE}/sign-in/finish`, listed(ONE));
  servers = new TeamServers({
    client: engine as unknown as EngineClient,
    chosen: { get: () => chosen, set: (id) => (chosen = id) },
    openExternal,
    changed: (state) => states.push(state),
    startAgain,
    toFront,
    now: () => now,
  });
  await servers.refresh();
});

/** What the browser does at the end of a login. */
async function browserComesBack(code = 'code'): Promise<number> {
  const [asked] = engine.bodies('/sign-in').slice(-1) as { port: number }[];
  const answer = await fetch(
    `http://127.0.0.1:${asked!.port}/signed-in?code=${code}&state=made-up-state`,
  );
  return answer.status;
}

describe('where the user works', () => {
  test('goes to a server and back, and starts the window again each time', () => {
    servers.use(TWO, '/projects/all');
    expect(servers.current).toBe(TWO);
    expect(startAgain).toHaveBeenLastCalledWith('/projects/all');
    servers.windowStarts();
    servers.use(null);
    expect(servers.current).toBeNull();
    expect(servers.nameOf(null)).toBe('this computer');
    expect(servers.nameOf(TWO)).toContain('Other team');
  });

  test('the old screens learn nothing of the new place', () => {
    states.length = 0;
    servers.use(TWO);
    expect(servers.isLeaving).toBe(true);
    expect(states).toEqual([]);
    servers.windowStarts();
    expect(servers.isLeaving).toBe(false);
  });

  test('another workspace has other servers, so the app is on this computer there', async () => {
    engine.servers = [listed(TWO)];
    await servers.refresh();
    expect(servers.current).toBeNull();
    engine.servers = [listed(ONE)];
    await servers.refresh();
    expect(servers.current).toBe(ONE);
  });

  test('keeps the list while the engine starts', async () => {
    engine.answers.set('GET ', { ...OVER, status: 503, code: 'engine_not_ready' });
    await servers.refresh();
    expect(servers.current).toBe(ONE);
    engine.answers.set('GET ', { ...OVER, status: 409, code: 'core.no_workspace' });
    await servers.refresh();
    expect(servers.current).toBeNull();
  });

  test('a server that is removed takes its screens with it', async () => {
    engine.servers = [listed(TWO)];
    expect(await servers.remove(ONE)).toEqual({ value: null, problem: null });
    expect(chosen).toBeNull();
    expect(startAgain).toHaveBeenCalledOnce();
  });
});

describe('signing in', () => {
  test('goes through the browser', async () => {
    chosen = null;
    await servers.signIn(ONE);
    expect(openExternal).toHaveBeenCalledWith(`${ADDRESS}/start`);
    expect(servers.state().signIn).toMatchObject({ server: ONE, step: 'browser' });
    expect(await browserComesBack()).toBe(200);
    expect(toFront).toHaveBeenCalled();
    expect(engine.bodies('/finish')).toEqual([{ code: 'code', state: 'made-up-state' }]);
    expect(servers.state().signIn).toBeNull();
    expect(chosen).toBe(ONE); // whoever signs in wants to work there
  });

  test('a browser that does not open leads to a code', async () => {
    openExternal.mockRejectedValueOnce(new Error('no browser')).mockResolvedValue();
    await servers.signIn(ONE);
    expect(engine.bodies('/sign-in')).toMatchObject([{ port: expect.any(Number) }, { port: null }]);
    expect(servers.state().signIn).toMatchObject({ step: 'code', url: `${ADDRESS}/start` });
    engine.answers.set(`POST /${ONE}/sign-in/finish`, { ...OVER, status: 400, code: 'wrong' });
    expect((await servers.giveCode('typo')).problem?.code).toBe('wrong');
    expect(servers.state().signIn?.step).toBe('code'); // the user corrects it on the same form
    engine.answers.set(`POST /${ONE}/sign-in/finish`, listed(ONE));
    expect((await servers.giveCode('right')).problem).toBeNull();
    expect(servers.state().signIn).toBeNull();
  });

  test('asks when there are several logins, or none', async () => {
    const logins = [
      { id: 'a', name: 'A' },
      { id: 'b', name: 'B' },
    ];
    engine.answers.set(`GET /${ONE}/logins`, { sign_in: 'people', logins, needs_setup: false });
    await servers.signIn(ONE);
    expect(servers.state().signIn).toMatchObject({ step: 'choose', logins });
    await servers.signIn(ONE, { login: 'b' });
    expect(engine.bodies('/sign-in')).toMatchObject([{ login_id: 'b' }]);
    engine.answers.set(`GET /${ONE}/logins`, { sign_in: 'people', logins: [], needs_setup: true });
    await servers.signIn(ONE);
    expect(servers.state().signIn).toMatchObject({ step: 'choose', needsSetup: true });
  });

  test('never opens a page of somebody else', async () => {
    engine.answers.set(`POST /${ONE}/sign-in`, { url: 'https://evil.test/start', state: 's' });
    await servers.signIn(ONE);
    expect(openExternal).not.toHaveBeenCalled();
    expect(servers.state().signIn).toMatchObject({
      step: 'failed',
      problem: { code: 'desktop.wrong_sign_in_page' },
    });
  });

  test('shows why the server refuses, and tells the browser', async () => {
    await servers.signIn(ONE);
    engine.answers.set(`POST /${ONE}/sign-in/finish`, { ...OVER, status: 403, code: 'no_role' });
    expect(await browserComesBack()).toBe(400);
    expect(servers.state().signIn).toMatchObject({ step: 'failed', problem: { code: 'no_role' } });
  });

  test('a late answer of a sign-in that was stopped changes nothing', async () => {
    const late = servers.signIn(ONE);
    servers.cancelSignIn();
    await late;
    expect(openExternal).not.toHaveBeenCalled();
    expect(servers.state().signIn).toBeNull();
    expect((await servers.giveCode('late')).problem?.code).toBe('desktop.sign_in_over');
  });
});

describe('a session that ends', () => {
  test('holds the requests, and sends them after the same person has signed in', async () => {
    const both = Promise.all([
      servers.signedInAgain(ONE, OVER),
      servers.signedInAgain(ONE, { ...OVER, detail: 'Later.' }),
    ]);
    expect(servers.state().signIn).toMatchObject({ step: 'ended', problem: OVER });
    await servers.signIn(ONE);
    await browserComesBack();
    expect(await both).toEqual([true, true]);
    expect(startAgain).not.toHaveBeenCalled(); // what was typed is still there
  });

  test('sends nothing in the name of somebody else', async () => {
    const held = servers.signedInAgain(ONE, OVER);
    engine.answers.set(`POST /${ONE}/sign-in/finish`, listed(ONE, { person_id: 'ben' }));
    await servers.signIn(ONE);
    await browserComesBack();
    expect(await held).toBe(false);
    expect(startAgain).toHaveBeenCalledWith('/');
  });

  test('“Not now” ends the waiting, and the app does not ask again by itself', async () => {
    const held = servers.signedInAgain(ONE, OVER);
    servers.cancelSignIn();
    expect(await held).toBe(false);
    expect(await servers.signedInAgain(ONE, OVER)).toBe(false);
    expect(servers.state().signIn).toBeNull();
  });

  test('a screen that is gone waits for nothing', async () => {
    const screen = new AbortController();
    const held = servers.signedInAgain(ONE, OVER, screen.signal);
    screen.abort();
    expect(await held).toBe(false);
    const next = servers.signedInAgain(ONE, OVER);
    servers.windowStarts();
    expect(await next).toBe(false);
    expect(servers.state().signIn).toBeNull();
  });

  test('a request to a server where the user does not work fails at once', async () => {
    expect(await servers.signedInAgain(TWO, OVER)).toBe(false);
    expect(await servers.signedInAgain('unknown', OVER)).toBe(false);
  });

  test('signing out goes back to this computer and does not ask to sign in', async () => {
    engine.answers.set(`POST /${ONE}/sign-out`, { ended_there: false });
    const { value } = await servers.signOut(ONE);
    expect(value).toEqual({ endedThere: false });
    expect(chosen).toBeNull();
    expect(startAgain).toHaveBeenCalledWith('/');
    expect(states.every((state) => state.signIn === null)).toBe(true);
  });
});

test('typing for a long time keeps the session open', () => {
  engine.asked.length = 0;
  servers.noteInput();
  expect(engine.asked).toEqual([]);
  now = 5 * 60_000;
  servers.noteInput();
  servers.noteInput();
  const path = onServer(ONE, '/api/v1/security/session');
  expect(engine.asked).toEqual([{ path }]);
});

test('says since when the pages are copies, by the oldest one, until the server is back', () => {
  servers.noteCopy('2026-01-01T10:00:00Z');
  servers.noteCopy('2026-01-01T09:00:00Z');
  servers.noteCopy('2026-01-01T11:00:00Z');
  expect(servers.state().copyOf).toBe('2026-01-01T09:00:00Z');
  servers.noteCopy(null);
  expect(servers.state().copyOf).toBeNull();
});

test('asks about the version only when the server has another one', async () => {
  engine.asked.length = 0;
  expect(await servers.problemWithVersion('0.1.0')).toBeNull();
  expect(engine.asked).toEqual([]);
  expect(await servers.problemWithVersion('0.2.0')).toBeNull();
  const old = { ...OVER, status: 409, code: 'desktop.app_too_old' };
  engine.answers.set(`GET /${ONE}/logins`, old);
  expect((await servers.problemWithVersion('99.0.0'))?.code).toBe('desktop.app_too_old');
});
