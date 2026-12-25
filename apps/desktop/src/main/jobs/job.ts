/** What the app knows about a piece of slow work, whether the engine calls it a job or a training run. */
import type { Schemas } from '@nexgile/api-client';

export type Job = Pick<
  Schemas['JobInfo'],
  | 'id'
  | 'title'
  | 'state'
  | 'done'
  | 'total'
  | 'seconds'
  | 'seconds_left'
  | 'code'
  | 'reason'
  | 'next_step'
  | 'can_pause'
  | 'stopping'
  | 'screen_path'
>;
export type JobAction = 'pause' | 'resume' | 'cancel';

/** It works on something now, or will as soon as another job is done. */
export const isWorking = (job: Job): boolean => job.state === 'running' || job.state === 'queued';
export const isActive = (job: Job): boolean => isWorking(job) || job.state === 'paused';
/** The engine paused it and says why. When the user pauses a job, there is no reason. */
export const waitsForAnAnswer = (job: Job): boolean => job.state === 'paused' && job.code !== null;
