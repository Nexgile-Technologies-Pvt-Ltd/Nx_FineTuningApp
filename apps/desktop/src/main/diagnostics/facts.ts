/**
 * What the engine knows that helps support.
 *
 * Each value is picked by name and checked by its form. So a new field of the engine, a title,
 * a file name or the reason that a library gave can never get in by itself.
 */
import type { Schemas } from '@nexgile/api-client';

import type { ApiRequest, ApiResponse, Problem } from '../../preload/contract';

export interface FactClient {
  request(request: ApiRequest, signal?: AbortSignal): Promise<ApiResponse>;
}

/** The engine can be busy, or hang. Support needs the rest then all the more. */
const PATIENCE = 15_000;
const JOBS = 200;

/** Why something is not there. */
interface Missing {
  not_available: string | null;
}
type Answer<T> = { value: T } | { missing: Missing };

const CODE = /^[A-Za-z][\w.-]{0,80}$/;
/** A word of our own code, such as a state or the code of an error. Never a sentence. */
export function code(value: unknown): string | null {
  if (typeof value !== 'string' || value === '') return null;
  return CODE.test(value) ? value : '<hidden>';
}

const version = (value: unknown): string | null =>
  typeof value === 'string' && /^\d[\w.+-]{0,40}$/.test(value) ? value : null;
const time = (value: unknown): string | null =>
  typeof value === 'string' && /^\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)$/.test(value)
    ? value
    : null;
/** The API sends big numbers as text. */
const number = (value: unknown): number | null =>
  value === null || value === '' || !Number.isFinite(Number(value)) ? null : Number(value);
const list = <T>(value: readonly T[] | undefined): readonly T[] =>
  Array.isArray(value) ? value : [];

export interface EngineFacts {
  hardware: unknown;
  network: unknown;
  engine: unknown;
  jobs: readonly JobFacts[] | Missing;
  /** The code of the reason that no workspace is open. */
  workspaceProblem: string | null;
  /** They must not appear anywhere. */
  names: string[];
}

export interface JobFacts {
  kind: string | null;
  state: string | null;
  code: string | null;
  done: number | null;
  total: number | null;
  seconds: number | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export async function engineFacts(client: FactClient): Promise<EngineFacts> {
  const ask = async <T>(path: string, query?: ApiRequest['query']): Promise<Answer<T>> => {
    const answer = await client.request(
      { path, ...(query ? { query } : {}) },
      AbortSignal.timeout(PATIENCE),
    );
    try {
      const value = JSON.parse(new TextDecoder().decode(answer.body)) as unknown;
      if (answer.ok) return { value: value as T };
      return { missing: { not_available: code((value as Problem).code) } };
    } catch {
      return { missing: { not_available: `status_${answer.status}` } };
    }
  };
  const [status, workspaces, storage, packs, jobs, network, hardware, teams] = await Promise.all([
    ask<Schemas['CoreStatus']>('/api/v1/core/status'),
    ask<Schemas['WorkspaceInfo'][]>('/api/v1/core/workspaces'),
    ask<Schemas['Storage']>('/api/v1/core/storage'),
    ask<Schemas['PackList']>('/api/v1/compute/packs'),
    ask<Schemas['Page_JobInfo_']>('/api/v1/core/jobs', { limit: JOBS }),
    ask<Schemas['NetworkSettings']>('/api/v1/security/network-settings'),
    ask<Schemas['SupportCopy']>('/api/v1/compute/probe/support-copy'),
    ask<Schemas['TeamServerList']>('/api/v1/desktop/team-servers'),
  ]);
  const known = 'value' in workspaces ? list(workspaces.value) : [];
  const servers = 'value' in teams ? list(teams.value.items) : [];
  const open = 'value' in status ? status.value.workspace : null;
  const problem = 'value' in status ? status.value.workspace_problem : null;
  return {
    hardware: of(hardware, ({ content }) => JSON.parse(content) as unknown),
    network: of(network, ({ offline, proxy, certificate_file }) => ({
      offline: Boolean(offline),
      proxy: proxy === 'system' || proxy === 'none' ? proxy : 'own address',
      own_certificate: Boolean(certificate_file),
    })),
    engine: {
      about: of(status, (value) => ({
        version: version(value.version),
        modules: Object.fromEntries(
          list(value.modules).map(({ name, source }) => [code(name), code(source)]),
        ),
      })),
      workspaces: 'value' in workspaces ? known.length : null,
      workspace_open: open !== null,
      workspace_problem: code(problem?.code),
      team_servers: of(teams, () =>
        servers.map((one) => ({
          version: version(one.version),
          sign_in: code(one.sign_in),
          is_signed_in: Boolean(one.is_signed_in),
        })),
      ),
      storage: of(storage, (value) => ({
        database_bytes: number(value.database_bytes),
        log_bytes: number(value.log_bytes),
        longest_read_seconds: number(value.longest_read_seconds),
        free_bytes: number(value.free_bytes),
      })),
      packs: of(packs, ({ items }) =>
        list(items).map((pack) => ({
          kind: code(pack.kind),
          state: code(pack.state),
          installed: list(pack.installed_versions).map(version),
        })),
      ),
    },
    jobs: of(jobs, ({ items }) => list(items).map(jobFacts)),
    workspaceProblem: code(problem?.code),
    names: [open?.name, ...[...known, ...servers].map(({ name }) => name)].filter(
      (name): name is string => typeof name === 'string',
    ),
  };
}

/** The title, the reason and the note of a job can hold the name of a file, so they stay out. */
const jobFacts = (job: Schemas['JobInfo']): JobFacts => ({
  kind: code(job.kind),
  state: code(job.state),
  code: code(job.code),
  done: number(job.done),
  total: number(job.total),
  seconds: number(job.seconds),
  created_at: time(job.created_at),
  started_at: time(job.started_at),
  finished_at: time(job.finished_at),
});

function of<T, R>(answer: Answer<T>, pick: (value: T) => R): R | Missing {
  if ('missing' in answer) return answer.missing;
  try {
    return pick(answer.value);
  } catch {
    // It has another form than this version of the app expects.
    return { not_available: 'unexpected_answer' };
  }
}
