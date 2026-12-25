import { describe, expect, it, vi } from 'vitest';

import type { ApiRequest, ApiResponse, EngineState } from '../../preload/contract';
import { HeldEngine } from './held-engine';
import { Workspaces } from './workspaces';

const answer = (status: number, value: unknown): ApiResponse => ({
  status,
  ok: status < 300,
  headers: {},
  body: new TextEncoder().encode(JSON.stringify(value)),
});

/** Workspaces, the one that was used last first, and what happens when each is opened. */
function engine(workspaces: Record<string, string | null>, damagedCopy: string[] = []) {
  const calls: string[] = [];
  const restored = new Set<string>();
  return {
    calls,
    request: async ({ method = 'GET', path }: ApiRequest): Promise<ApiResponse> => {
      if (method === 'GET') {
        return answer(200, [
          ...Object.keys(workspaces).map((id) => ({ id, name: `Workspace ${id}`, folder: id })),
          { id: null, name: null, folder: '/unplugged' },
        ]);
      }
      const [id = '', action] = path.split('/').slice(-2);
      calls.push(`${action} ${id}`);
      if (action === 'restore') {
        if (damagedCopy.includes(id)) return answer(404, { code: 'core.no_backup' });
        restored.add(id);
        return answer(200, { made_at: '2026-12-25T07:59:00Z', reason: 'upgrade', size_bytes: 1 });
      }
      const code = restored.has(id) ? null : workspaces[id];
      return code ? answer(409, { code }) : answer(200, { id });
    },
  };
}

describe('after an update', () => {
  it('opens each workspace, and ends with the one that was used last', async () => {
    const fake = engine({ a: null, b: null, c: null });
    const progress = vi.fn();
    expect(await new Workspaces(fake).tryAll(progress)).toBeNull();
    expect(fake.calls).toEqual(['open c', 'open b', 'open a']);
    expect(progress.mock.calls).toEqual([
      [0, 3],
      [1, 3],
      [2, 3],
    ]);
  });

  it('stops at the first one that the new version cannot open', async () => {
    const fake = engine({ a: null, b: 'core.upgrade_failed', c: null });
    expect(await new Workspaces(fake).tryAll(() => {})).toBe('core.upgrade_failed');
    expect(fake.calls).toEqual(['open c', 'open b']);
  });

  it('does not blame the new version for a locked or missing one', async () => {
    const fake = engine({
      a: 'core.workspace_in_use',
      b: 'security.workspace_locked',
      c: 'core.disk_full',
    });
    expect(await new Workspaces(fake).tryAll(() => {})).toBeNull();
  });

  it('counts an engine that ends in the middle as a mistake of the new version', async () => {
    const request = async (): Promise<ApiResponse> => answer(503, { code: 'engine_not_ready' });
    expect(await new Workspaces({ request }).tryAll(() => {})).toBe('engine_not_ready');
  });
});

it('puts back only the workspaces that the newer version changed', async () => {
  const fake = engine({ a: 'core.workspace_too_new', b: null, c: 'core.workspace_too_new' }, ['c']);
  expect(await new Workspaces(fake).putBack(() => {})).toEqual({
    restored: [{ name: 'Workspace a', copyFrom: '2026-12-25T07:59:00Z' }],
    failed: ['Workspace c'],
  });
  expect(fake.calls).toEqual(['open c', 'restore c', 'open b', 'open a', 'restore a']);
});

it('the screens see an engine that is still starting while the workspaces are tried', () => {
  let state: EngineState = { status: 'starting', attempt: 0 };
  let tell: (state: EngineState) => void = () => {};
  const held = new HeldEngine({
    address: () => ({ port: 1, token: 't' }),
    state: () => state,
    onState: (listener) => {
      tell = listener;
      return () => {};
    },
    retry: () => {},
  });
  const seen: string[] = [];
  held.onState(({ status, progress }) => seen.push(`${status} ${progress?.step ?? ''}`.trim()));
  held.hold('Checking');
  state = { status: 'ready', attempt: 0 };
  tell(state);
  expect(held.address()).toBeNull();
  held.release();
  held.release();
  expect(held.address()).not.toBeNull();
  expect(seen).toEqual(['starting Checking', 'starting Checking', 'ready']);
});
