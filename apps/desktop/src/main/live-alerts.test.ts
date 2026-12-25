// @vitest-environment node
import { describe, expect, it } from 'vitest';

import type { ApiRequest, NotificationRequest } from '../preload/contract';
import type { EngineLink } from './engine/link';
import { answer } from './jobs/fake-jobs';
import { LiveAlerts } from './live-alerts';

const link: EngineLink = {
  address: () => ({ port: 9, token: 'x' }),
  state: () => ({ status: 'ready', attempt: 0 }),
  onState: () => () => {},
  retry: () => {},
};
const LINE = 'line-1';

function setUp(
  ids: string[],
  options: { window?: boolean; works?: boolean; status?: number } = {},
) {
  const open = new Set(ids);
  const state = { window: options.window ?? false };
  const notes: NotificationRequest[] = [];
  const alerts = new LiveAlerts(
    link,
    {
      request: ({ path, json }: ApiRequest) => {
        if (path.endsWith('/shown')) {
          for (const id of (json as { alert_ids: string[] }).alert_ids) open.delete(id);
          return answer(204, null);
        }
        const items = [...open].map((id) => ({
          id,
          title: `Made up: ${id} got worse`,
          detail: 'It answers 4 of 50 questions less well.',
          line_id: id === 'all' ? null : LINE,
        }));
        return answer(options.status ?? 200, items);
      },
    },
    {
      hasWindow: () => state.window,
      notify: (note) => {
        notes.push(note);
        return Promise.resolve(options.works ?? true);
      },
    },
  );
  return { alerts, notes, open, state };
}

describe('alerts about live models', () => {
  it('are shown once, and lead to their screen', async () => {
    const { alerts, notes, open } = setUp(['a', 'all']);
    await alerts.look();
    await alerts.look();
    expect(notes).toEqual([
      {
        title: 'Made up: a got worse',
        body: 'It answers 4 of 50 questions less well.',
        route: `/monitoring/lines/${LINE}`,
      },
      expect.objectContaining({ route: '/monitoring' }),
    ]);
    expect(open.size).toBe(0);
  });

  it('are one note when there are many', async () => {
    const { alerts, notes, open } = setUp(['a', 'b', 'c', 'd']);
    await alerts.look();
    expect(notes.map((note) => note.title)).toEqual(['4 alerts about live models']);
    expect(open.size).toBe(0);
  });

  it('are left to the screens while a window is open', async () => {
    const { alerts, notes, state } = setUp(['a'], { window: true });
    await alerts.look();
    expect(notes).toEqual([]);
    state.window = false;
    await alerts.look();
    expect(notes).toHaveLength(1);
  });

  it('stay new when the system does not show them, and are no problem without monitoring', async () => {
    const silent = setUp(['a'], { works: false });
    await silent.alerts.look();
    expect(silent.open.size).toBe(1);
    const without = setUp(['a'], { status: 404 });
    await without.alerts.look();
    expect(without.notes).toEqual([]);
  });
});
