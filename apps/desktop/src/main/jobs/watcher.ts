/**
 * Knows which jobs are active, whether a window is open or not, and says when one ends.
 */
import type { ApiRequest, ApiResponse } from '../../preload/contract';
import { EventStream } from '../engine/events';
import type { EngineLink } from '../engine/link';
import { isActive, type Job, type JobAction, waitsForAnAnswer } from './job';
import { TrainingWork } from './training';

const JOBS = '/api/v1/core/jobs';
/** Progress arrives twice a second for each job. One look in this time is enough. */
const LOOK_EVERY = 1000;
/** No event says that a training run began or how far it is, and any event can be lost. */
const LOOK_ANYWAY = 10_000;
const RUN_FINISHED = 'training.run.finished';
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
  /** The training runs changed since the last look, or somebody wants to know now. */
  private isStale = true;
  private readonly training = new TrainingWork(async (method, path) => {
    const answer = await this.client.request({ method, path });
    return { status: answer.status, value: answer.ok ? read(answer) : null };
  });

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
      { topics: ['jobs', 'events', RUN_FINISHED] },
      {
        onEvents: (events) => {
          for (const { topic, data } of events) {
            if (topic === RUN_FINISHED) this.isStale = true;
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
    this.isStale = true;
    return this.update();
  }

  /** Also looks after these from now on, which the app remembers from an earlier start. */
  follow(ids: readonly string[]): Promise<void> {
    this.training.follow(ids);
    return this.look();
  }

  async act(id: string, action: JobAction): Promise<boolean> {
    const isDone = TrainingWork.owns(id)
      ? await this.training.act(id, action)
      : (await this.client.request({ method: 'POST', path: `${JOBS}/${id}/${action}` })).ok;
    await this.look();
    return isDone;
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

  private update(): Promise<void> {
    const load = async (): Promise<void> => {
      // Somebody may ask in the middle of a look, after a change that this look did not see.
      do await this.load();
      while (this.isStale);
    };
    this.looking ??= load().finally(() => {
      this.looking = null;
    });
    return this.looking;
  }

  private lookSoon(): void {
    this.timer ??= setTimeout(
      () => {
        this.timer = null;
        void this.update();
      },
      Math.max(0, this.lastLook + LOOK_EVERY - Date.now()),
    );
  }

  private async load(): Promise<void> {
    const isStale = this.isStale;
    this.isStale = false;
    if (!this.link.address()) return;
    this.lastLook = Date.now();
    const touched = [...this.touched];
    this.touched.clear();
    const list = await this.get<{ items: Job[] }>(JOBS, { state: 'active', limit: 200 });
    if (!list) return;
    const training = await this.training.look(isStale);
    const before = this.jobs;
    const now = new Map([...list.items, ...training.active].map((job) => [job.id, job]));

    const news = list.items.filter((job) => {
      const old = before.get(job.id);
      // At the first look, the screens show what waits. A notification is for what happens now.
      return waitsForAnAnswer(job) && this.started && !(old && waitsForAnAnswer(old));
    });
    const gone = new Set(
      [...before.keys(), ...touched].filter((id) => !now.has(id) && !TrainingWork.owns(id)),
    );
    for (const id of gone) {
      const job = await this.get<Job>(`${JOBS}/${id}`);
      if (job && !isActive(job)) news.push(job);
    }
    news.push(...training.news);

    this.jobs = now;
    this.started = true;
    for (const listener of this.listeners) {
      listener.onActive?.(this.active());
      for (const job of news) listener.onNews?.(job);
    }
  }

  private async get<T>(path: string, query?: ApiRequest['query']): Promise<T | null> {
    const answer = await this.client.request({ path, ...(query ? { query } : {}) });
    return answer.ok ? (read(answer) as T | null) : null;
  }
}

function read(answer: ApiResponse): unknown {
  try {
    return JSON.parse(new TextDecoder().decode(answer.body));
  } catch {
    return null;
  }
}
