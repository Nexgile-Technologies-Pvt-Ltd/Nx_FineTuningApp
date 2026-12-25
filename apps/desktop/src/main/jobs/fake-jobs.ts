/** For tests: made-up jobs, and an engine that answers with them. */
import type { ApiRequest, ApiResponse } from '../../preload/contract';
import type { Job, JobClient } from './watcher';

export function job(values: Partial<Job> = {}): Job {
  return {
    id: 'job-1',
    kind: 'sample.train',
    title: 'Sample: Train Claims',
    state: 'running',
    project_id: null,
    screen_path: null,
    done: '42',
    total: '100',
    note: null,
    seconds_left: null,
    seconds: 100,
    code: null,
    reason: null,
    next_step: null,
    can_pause: true,
    can_start_again: false,
    stopping: null,
    is_saved: true,
    created_at: '2026-12-25T09:00:00Z',
    started_at: '2026-12-25T09:00:00Z',
    finished_at: null,
    changed_at: '2026-12-25T09:00:00Z',
    ...values,
  };
}

const ACTIVE = ['running', 'queued', 'paused'];

export class FakeJobs implements JobClient {
  readonly jobs = new Map<string, Job>();
  /** What was asked for, without the looks. */
  readonly calls: string[] = [];
  /** Jobs that never finish pausing. */
  readonly stuck = new Set<string>();

  constructor(...jobs: Job[]) {
    for (const one of jobs) this.jobs.set(one.id, one);
  }

  change(id: string, values: Partial<Job>): void {
    const old = this.jobs.get(id);
    if (old) this.jobs.set(id, { ...old, ...values });
  }

  request({ method = 'GET', path }: ApiRequest): Promise<ApiResponse> {
    const [, id, action] = /^\/api\/v1\/core\/jobs(?:\/([^/]+))?(?:\/(\w+))?$/.exec(path) ?? [];
    if (!id) {
      const items = [...this.jobs.values()].filter((one) => ACTIVE.includes(one.state));
      return answer(200, { items, next_cursor: null });
    }
    if (method === 'POST' && action) {
      this.calls.push(`${action} ${id}`);
      if (action === 'pause')
        this.change(id, this.stuck.has(id) ? { stopping: 'pause' } : { state: 'paused' });
      if (action === 'resume') this.change(id, { state: 'queued', stopping: null });
      if (action === 'cancel') this.change(id, { state: 'cancelled' });
    }
    const found = this.jobs.get(id);
    return found ? answer(200, found) : answer(404, {});
  }
}

const answer = (status: number, value: unknown): Promise<ApiResponse> =>
  Promise.resolve({
    status,
    ok: status < 300,
    headers: {},
    body: new TextEncoder().encode(JSON.stringify(value)),
  });
