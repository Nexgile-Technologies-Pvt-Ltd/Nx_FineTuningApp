// @vitest-environment node
import { beforeEach, expect, test, vi } from 'vitest';

import type { ApiResponse, Problem } from '../../preload/contract';
import type { EngineClient } from '../engine/client';
import { BACKGROUND, ScreenRequests } from './screens';
import type { TeamServers } from './servers';

const ONE = '0190a000-0000-7000-8000-000000000001';
const THERE = `/api/v1/desktop/team-servers/${ONE}`;

const answer = (body: unknown, status = 200, headers = {}): ApiResponse => ({
  status,
  ok: status < 400,
  headers,
  body: new TextEncoder().encode(JSON.stringify(body)),
});
const problem = (code: string, status: number): ApiResponse =>
  answer({ status, code, detail: `Because of ${code}.`, next_step: 'Wait.' }, status);
const read = (got: ApiResponse) => JSON.parse(new TextDecoder().decode(got.body));

const request = vi.fn<EngineClient['request']>();
const upload = vi.fn<EngineClient['upload']>();
const download = vi.fn<EngineClient['download']>();
const servers = {
  current: ONE as string | null,
  isLeaving: false,
  refresh: vi.fn(async () => {}),
  signedInAgain: vi.fn(async () => true),
  noteCopy: vi.fn(),
  noteUse: vi.fn(),
  problemWithVersion: vi.fn(async (): Promise<Problem | null> => null),
};
let isInUse: boolean;
let screens: ScreenRequests;

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(servers, { current: ONE, isLeaving: false });
  servers.signedInAgain.mockResolvedValue(true);
  servers.problemWithVersion.mockResolvedValue(null);
  for (const mock of [request, upload, download]) mock.mockReset().mockResolvedValue(answer({}));
  isInUse = true;
  screens = new ScreenRequests(
    { request, upload, download } as unknown as EngineClient,
    servers as unknown as TeamServers,
    () => isInUse,
  );
});

test('goes to the server on which the user works, or to this computer', async () => {
  await screens.request({ path: '/api/v1/projects' });
  expect(request.mock.calls[0]?.[0].path).toBe(`${THERE}/api/v1/projects`);
  await screens.request({ path: '/api/v1/projects', headers: { 'X-NX-On-This-Computer': '1' } });
  expect(request.mock.calls[1]?.[0].path).toBe('/api/v1/projects');
  servers.current = null;
  await screens.request({ path: '/api/v1/projects' });
  expect(request.mock.calls[2]?.[0].path).toBe('/api/v1/projects');
  await screens.upload('/api/v1/documents', [], {}, undefined);
  expect(upload.mock.calls[0]?.[0]).toBe('/api/v1/documents');
});

test('files go up and down on the same way', async () => {
  await screens.upload('/api/v1/documents', [{ field: 'file', file: '/a' }], {}, undefined);
  expect(upload.mock.calls[0]?.[0]).toBe(`${THERE}/api/v1/documents`);
  await screens.download('/api/v1/export', { a: '1' }, '/target');
  expect(download).toHaveBeenCalledWith(`${THERE}/api/v1/export`, { a: '1' }, '/target');
});

test('marks what nobody has asked for, so that an empty chair does not keep a session', async () => {
  await screens.request({ path: '/api/v1/jobs' });
  expect(request.mock.calls[0]?.[2]).toEqual({});
  expect(servers.noteUse).toHaveBeenCalledOnce();
  isInUse = false;
  await screens.request({ path: '/api/v1/jobs' });
  expect(request.mock.calls[1]?.[2]).toEqual(BACKGROUND);
  expect(servers.noteUse).toHaveBeenCalledOnce();
});

test('a session that ends costs no request', async () => {
  const over = problem('desktop.server_signed_out', 401);
  request.mockResolvedValueOnce(over).mockResolvedValueOnce(answer({ id: 'new' }, 201));
  const body = { method: 'POST' as const, path: '/api/v1/projects', json: { name: 'Typed' } };
  expect(read(await screens.request(body))).toEqual({ id: 'new' });
  expect(request.mock.calls.map(([sent]) => sent.json)).toEqual([body.json, body.json]);

  servers.signedInAgain.mockResolvedValue(false);
  request.mockResolvedValue(over);
  expect((await screens.request(body)).status).toBe(401);
});

test('a refusal of the server itself is not a session that has ended', async () => {
  request.mockResolvedValue(problem('sources.password_wrong', 401));
  expect((await screens.request({ path: '/api/v1/sources' })).status).toBe(401);
  expect(servers.signedInAgain).not.toHaveBeenCalled();
});

test('notes whether the pages are copies', async () => {
  request.mockResolvedValueOnce(answer([], 200, { 'x-nx-copy-of': '2026-01-01T09:00:00Z' }));
  await screens.request({ path: '/api/v1/projects' });
  expect(servers.noteCopy).toHaveBeenLastCalledWith('2026-01-01T09:00:00Z');
  request.mockResolvedValueOnce(problem('desktop.server_away', 503));
  await screens.request({ path: '/api/v1/jobs' });
  expect(servers.noteCopy).toHaveBeenCalledOnce(); // says nothing about the copies
  await screens.request({ path: '/api/v1/projects' });
  expect(servers.noteCopy).toHaveBeenLastCalledWith(null);
});

test('screens of the place before reach nobody', async () => {
  servers.isLeaving = true;
  const all = [
    screens.request({ method: 'POST', path: '/api/v1/projects' }),
    screens.upload('/api/v1/documents', [], {}, undefined),
    screens.download('/api/v1/export', {}, '/target'),
  ];
  expect((await Promise.all(all)).map((one) => one.ok)).toEqual([false, false, false]);
  for (const mock of [request, upload, download]) expect(mock).not.toHaveBeenCalled();
});

test.each([
  ['desktop.server_signed_out', 401, 'desktop.server_signed_out'],
  ['security.setup_code_not_allowed', 403, 'desktop.server_setup'],
  ['desktop.app_too_old', 409, 'desktop.app_too_old'],
  ['desktop.server_certificate', 503, 'desktop.server_away'],
])(
  'without a status of the server, a page of its own says why (%s)',
  async (code, status, page) => {
    request.mockResolvedValue(problem(code, status));
    const got = await screens.request({ path: '/api/v1/core/status' });
    expect(got.status).toBe(200);
    const { workspace, workspace_problem: why } = read(got);
    expect(workspace).toBeNull();
    expect(why).toMatchObject({ code: page, detail: `Because of ${code}.`, next_step: 'Wait.' });
    expect(servers.refresh).toHaveBeenCalledOnce();
    expect(servers.signedInAgain).not.toHaveBeenCalled();
  },
);

test('a server that was updated too far says so before any screen opens', async () => {
  request.mockResolvedValue(answer({ version: '99.0.0', workspace: { id: 'w' } }));
  const old = {
    status: 409,
    code: 'desktop.app_too_old',
    detail: 'Too old.',
    next_step: 'Update.',
  };
  servers.problemWithVersion.mockResolvedValueOnce(old);
  const path = '/api/v1/core/status';
  expect(read(await screens.request({ path })).workspace_problem.detail).toBe('Too old.');
  expect(read(await screens.request({ path })).workspace).toEqual({ id: 'w' });
});

test('without the engine, its own page counts', async () => {
  request.mockResolvedValue(problem('engine_not_ready', 503));
  expect((await screens.request({ path: '/api/v1/core/status' })).status).toBe(503);
});
