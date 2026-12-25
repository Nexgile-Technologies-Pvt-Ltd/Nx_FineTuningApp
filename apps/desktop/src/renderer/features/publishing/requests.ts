/** What the screens of this module ask the engine. */
import { type Schemas, unwrap } from '@nexgile/api-client';
import { engine } from '../../app/engine';

export type Version = Schemas['VersionDetail'];
export type Plan = Schemas['PlanView'];
export type Sending = Schemas['SendingView'];
export type Origin = Schemas['OriginView'];
type Job = Schemas['JobInfo'];

/** A sending, and what its job does now. */
export type Way = Sending & { job: Job | null };

export const loadVersion = (id: string, signal: AbortSignal): Promise<Version> =>
  unwrap(
    engine.GET('/api/v1/registry/versions/{version_id}', {
      params: { path: { version_id: id } },
      signal,
    }),
  );

/** The team server on which the user works, or null for this computer. */
export const openServer = async (): Promise<string | null> =>
  (await window.nx?.servers?.state())?.current ?? null;

export const loadServers = async (signal: AbortSignal) =>
  (await unwrap(engine.GET('/api/v1/desktop/team-servers', { signal }))).items;

export const loadProjects = (serverId: string, signal: AbortSignal) =>
  unwrap(
    engine.GET('/api/v1/publishing/servers/{server_id}/places', {
      params: { path: { server_id: serverId } },
      signal,
    }),
  );

export async function loadWays(versionId: string, signal: AbortSignal): Promise<Way[]> {
  const all = await unwrap(
    engine.GET('/api/v1/publishing/sendings', {
      params: { query: { version_id: versionId } },
      signal,
    }),
  );
  return Promise.all(
    all.map(async (one) => ({
      ...one,
      job: one.state === 'sending' && one.job_id ? await findJob(one.job_id, signal) : null,
    })),
  );
}

const findJob = (id: string, signal: AbortSignal): Promise<Job> =>
  unwrap(engine.GET('/api/v1/core/jobs/{job_id}', { params: { path: { job_id: id } }, signal }));

export const makePlan = (versionId: string, withRows: boolean): Promise<Plan> =>
  unwrap(
    engine.POST('/api/v1/publishing/plans', {
      body: { version_id: versionId, with_rows: withRows },
    }),
  );

export const send = (body: Schemas['NewSending']): Promise<Sending> =>
  unwrap(engine.POST('/api/v1/publishing/sendings', { body }));

export const goOn = (id: string): Promise<Sending> =>
  unwrap(
    engine.POST('/api/v1/publishing/sendings/{sending_id}/again', {
      params: { path: { sending_id: id } },
    }),
  );

export const giveUp = (jobId: string): Promise<unknown> =>
  unwrap(engine.POST('/api/v1/core/jobs/{job_id}/cancel', { params: { path: { job_id: jobId } } }));

export const loadOrigin = async (versionId: string, signal: AbortSignal): Promise<Origin | null> =>
  (
    await unwrap(
      engine.GET('/api/v1/publishing/origins/{version_id}', {
        params: { path: { version_id: versionId } },
        signal,
      }),
    )
  ).origin;
