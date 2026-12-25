/** The slow work of the whole workspace, from the engine (`core.jobs`). */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { engine } from './engine';
import type { JobSource } from './JobTray';
import { listenCalmly } from './live';

export type Job = Schemas['JobInfo'];

/** All that have not ended, and the last ones that have. */
async function load(signal: AbortSignal): Promise<readonly Job[]> {
  const get = (state: 'active' | 'ended', limit: number) =>
    unwrap(engine.GET('/api/v1/core/jobs', { params: { query: { state, limit } }, signal }));
  const [active, ended] = await Promise.all([get('active', 200), get('ended', 20)]);
  return [...active.items, ...ended.items];
}

export const engineJobs: JobSource = {
  load,
  find: (id, signal) =>
    unwrap(engine.GET('/api/v1/core/jobs/{job_id}', { params: { path: { job_id: id } }, signal })),
  listen: (changed) => listenCalmly(['jobs'], changed),
  act: async (id, action) => {
    const params = { params: { path: { job_id: id } } };
    switch (action) {
      case 'pause':
        await unwrap(engine.POST('/api/v1/core/jobs/{job_id}/pause', params));
        break;
      case 'resume':
        await unwrap(engine.POST('/api/v1/core/jobs/{job_id}/resume', params));
        break;
      case 'cancel':
        await unwrap(engine.POST('/api/v1/core/jobs/{job_id}/cancel', params));
        break;
      case 'start-again':
        await unwrap(engine.POST('/api/v1/core/jobs/{job_id}/start-again', params));
        break;
    }
  },
};
