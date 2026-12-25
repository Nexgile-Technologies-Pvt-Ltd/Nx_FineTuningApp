/**
 * Knows which jobs are active, whether a window is open or not, and says when one ends.
 */
import type { Schemas } from '@nexgile/api-client';

import type { ApiRequest, ApiResponse } from '../../preload/contract';
import { EventStream } from '../engine/events';
import type { EngineLink } from '../engine/link';

export type Job = Schemas['JobInfo'];
export type JobAction = 'pause' | 'resume' | 'cancel';

const JOBS = '/api/v1/core/jobs';
/** Progress arrives twice a second for each job. One look in this time is enough. */
const LOOK_EVERY = 1000;
/** In case an event was lost. */
const LOOK_ANYWAY = 30_000;
const STEP = 250;

export interface JobClient {
  request(request: ApiRequest, signal?: AbortSignal): Promise<ApiResponse>;
}

export interface JobListener {
  /** The active jobs, each time that something about them changed. */
  onActive?(jobs: readonly Job[]): void;
  /** A job ended, or the engine paused it for a reason that the user has to know. */
  onNews?(job: Job): void;
}

/** It works on something now, or will as soon as another job is done. */
export const isWorking = (job: Job): boolean => job.state === 'running' || job.state === 'queued';
const isActive = (job: Job): boolean => isWorking(job) || job.state === 'paused';
/** The engine paused it and says why. When the user pauses a job, there is no reason. */
export const waitsForAnAnswer = (job: Job): boolean => job.state === 'paused' && job.code !== null;

export class JobWatcher {
  private readonly listeners = new Set<JobListener>();
  private jobs = new Map<string, Job>();
  private touched = new Set<string>();
  private stream: EventStream | null = null;
  private timer: NodeJS.Timeout | null = null;
  private regular: NodeJS.Timeout | null = null;
  private lastLook = 0;
  private looking: Promise<void> | null = null;
  private started = false;

  constructor(
    private readonly link: EngineLink,
    private readonly client: JobClient,
  ) {}

  start(): void {
    this.link.onState(({ status }) => {
      if (status === 'ready') void this.look();
    });
    this.stream = new EventStream(
      this.link,
      { topics: ['jobs', 'events'] },
      {
        onEvents: (events) => {
          for (const { data } of events) {
            const id = (data as { id?: unknown } | null)?.id;
            if (typeof id === 'string') this.touched.add(id);
          }
          this.lookSoon();
        },
        onState: () => {},
      },
    );
    this.regular = setInterval(() => void this.look(), LOOK_ANYWAY);
    void this.look();
  }

  close(): void {
    this.stream?.close();
    if (this.regular) clearInterval(this.regular);
    if (this.timer) clearTimeout(this.timer);
  }

  listen(listener: JobListener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** Jobs that are running, waiting or paused. */
  active(): readonly Job[] {
    return [...this.jobs.values()];
  }

  /** Asks the engine now. While it does not answer, the last answer stays. */
  look(): Promise<void> {
    this.looking ??= this.load().finally(() => {
      this.looking = null;
    });
    return this.looking;
  }

  async act(id: string, action: JobAction): Promise<boolean> {
    const answer = await this.client.request({ method: 'POST', path: `${JOBS}/${id}/${action}` });
    await this.look();
    return answer.ok;
  }

  /** Waits until none of these jobs has a process any more. Returns false when it takes too long. */
  async untilStill(ids: readonly string[], within: number): Promise<boolean> {
    const until = Date.now() + within;
    for (;;) {
      await this.look();
      if (!ids.some((id) => this.jobs.get(id)?.state === 'running')) return true;
      if (Date.now() >= until) return false;
      await new Promise((resolve) => setTimeout(resolve, STEP));
    }
  }

  private lookSoon(): void {
    this.timer ??= setTimeout(
      () => {
        this.timer = null;
        void this.look();
      },
      Math.max(0, this.lastLook + LOOK_EVERY - Date.now()),
    );
  }

  private async load(): Promise<void> {
    if (!this.link.address()) return;
    this.lastLook = Date.now();
    const touched = [...this.touched];
    this.touched.clear();
    const list = await this.get<{ items: Job[] }>(JOBS, { state: 'active', limit: 200 });
    if (!list) return;
    const before = this.jobs;
    const now = new Map(list.items.map((job) => [job.id, job]));

    const news = list.items.filter((job) => {
      const old = before.get(job.id);
      // At the first look, the screens show what waits. A notification is for what happens now.
      return waitsForAnAnswer(job) && this.started && !(old && waitsForAnAnswer(old));
    });
    const gone = new Set([...before.keys(), ...touched].filter((id) => !now.has(id)));
    for (const id of gone) {
      const job = await this.get<Job>(`${JOBS}/${id}`);
      if (job && !isActive(job)) news.push(job);
    }

    this.jobs = now;
    this.started = true;
    for (const listener of this.listeners) {
      listener.onActive?.(list.items);
      for (const job of news) listener.onNews?.(job);
    }
  }

  private async get<T>(path: string, query?: ApiRequest['query']): Promise<T | null> {
    const answer = await this.client.request({ path, ...(query ? { query } : {}) });
    if (!answer.ok) return null;
    try {
      return JSON.parse(new TextDecoder().decode(answer.body)) as T;
    } catch {
      return null;
    }
  }
}
