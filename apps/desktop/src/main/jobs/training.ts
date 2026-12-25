/**
 * The training runs that are open, as jobs for the rest of the app.
 *
 * The engine does not have them in its list of jobs. So the app starts from those that have a worker, and reads each
 * one together with those that were started with it and wait for the same GPU.
 */
import type { Schemas } from '@nexgile/api-client';

import { isActive, type Job, type JobAction, waitsForAnAnswer } from './job';

type Run = Schemas['RunView'];
type RunAtWork = Schemas['RunAtWorkView'];
type Search = Schemas['SearchView'];

const TRAINING = '/api/v1/training';
const DESKTOP = '/api/v1/desktop';
/** A look at each change of another job would be too often, because no event says how far a run is. */
const LOOK_EVERY = 10_000;

/** What a screen of the app shows together. */
type Place = `launches/${string}` | `runs/${string}` | `searches/${string}`;

export interface Answer {
  status: number;
  value: unknown;
}
export type Ask = (method: 'GET' | 'POST', path: string) => Promise<Answer>;

const RUN = 'run:';
const SEARCH = 'search:';

export class TrainingWork {
  private readonly places = new Set<Place>();
  private readonly placeOf = new Map<string, Place>();
  /** The last answer about each run that has or had a worker. */
  private readonly progress = new Map<string, RunAtWork>();
  private readonly stopping = new Map<string, Job['stopping']>();
  /** IDs of runs to look for, beside those that have a worker. */
  private wanted = new Set<string>();
  /** Those of all places, also the ones that have ended. */
  private jobs = new Map<string, Job>();
  private lastLook = Number.NEGATIVE_INFINITY;

  constructor(private readonly ask: Ask) {}

  static owns(id: string): boolean {
    return id.startsWith(RUN) || id.startsWith(SEARCH);
  }

  /** Jobs that the app remembers from before, for example because it paused them. */
  follow(ids: readonly string[]): void {
    for (const id of ids) {
      if (id.startsWith(RUN)) this.wanted.add(id.slice(RUN.length));
      if (id.startsWith(SEARCH)) this.places.add(`searches/${id.slice(SEARCH.length)}`);
    }
  }

  /**
   * The runs and searches that are open, and those that the user should hear of now. Without `now`, the last answer is
   * good enough for some seconds.
   */
  async look(now: boolean): Promise<{ active: Job[]; news: Job[] }> {
    const news: Job[] = [];
    if (now || Date.now() - this.lastLook >= LOOK_EVERY) {
      this.lastLook = Date.now();
      await this.findPlaces();
      const found = new Map<string, Job>();
      for (const place of this.places) {
        const { jobs, isGone } = await this.read(place);
        for (const job of jobs) {
          const old = this.jobs.get(job.id);
          // What had ended before the app saw it is no news.
          if (old && isNews(job) && !isNews(old)) news.push(job);
          found.set(job.id, job);
        }
        if (isGone || !jobs.some(isActive)) this.places.delete(place);
      }
      this.jobs = found;
    }
    return { active: [...this.jobs.values()].filter(isActive), news };
  }

  async act(id: string, action: JobAction): Promise<boolean> {
    const old = this.jobs.get(id);
    const run = id.startsWith(RUN) ? id.slice(RUN.length) : null;
    const path =
      run === null
        ? `${TRAINING}/searches/${id.slice(SEARCH.length)}/${action}`
        : action === 'pause' && old?.state === 'queued'
          ? `${DESKTOP}/training-waiting/${run}/pause`
          : `${TRAINING}/runs/${run}/${action}`;
    const { status } = await this.ask('POST', path);
    const isDone = status < 300;
    // Saving a checkpoint takes a while, and the engine does not say that a run is about to stop.
    if (isDone && action !== 'resume' && old?.state === 'running') this.stopping.set(id, action);
    return isDone;
  }

  private async findPlaces(): Promise<void> {
    const ids = this.wanted;
    this.wanted = new Set();
    const atWork = await this.get<Schemas['TrainingAtWork']>(`${DESKTOP}/training-at-work`);
    for (const run of atWork?.runs ?? []) {
      this.progress.set(run.run_id, run);
      ids.add(run.run_id);
    }
    for (const id of ids) {
      let place = this.placeOf.get(id);
      if (!place) {
        const run = await this.get<Run>(`${TRAINING}/runs/${id}`);
        if (!run) continue;
        place = run.search_id
          ? `searches/${run.search_id}`
          : run.launch_id
            ? `launches/${run.launch_id}`
            : `runs/${id}`;
        this.placeOf.set(id, place);
      }
      this.places.add(place);
    }
  }

  private async read(place: Place): Promise<{ jobs: Job[]; isGone: boolean }> {
    const { status, value } = await this.ask('GET', `${TRAINING}/${place}`);
    if (status >= 300) {
      const old = [...this.jobs.values()].filter((job) => this.isIn(job, place));
      return status === 404 ? { jobs: [], isGone: true } : { jobs: old, isGone: false };
    }
    if (place.startsWith('searches/'))
      return { jobs: [this.ofSearch(value as Search)], isGone: false };
    const runs = place.startsWith('launches/')
      ? (value as Schemas['LaunchDetail']).runs
      : [value as Run];
    for (const run of runs) this.placeOf.set(run.id, place);
    return { jobs: runs.map((run) => this.ofRun(run)), isGone: false };
  }

  private isIn(job: Job, place: Place): boolean {
    return job.id.startsWith(SEARCH)
      ? place === `searches/${job.id.slice(SEARCH.length)}`
      : place === this.placeOf.get(job.id.slice(RUN.length));
  }

  private ofRun(run: Run): Job {
    const id = `${RUN}${run.id}`;
    const progress = this.progress.get(run.id);
    return {
      id,
      title: `Train ${run.name}`,
      state: run.state,
      done: text(progress?.step),
      total: text(progress?.total_steps),
      seconds: progress?.seconds ?? between(run.started_at, run.ended_at),
      seconds_left: progress?.seconds_left ?? null,
      code: run.code,
      reason: run.reason,
      next_step: run.next_step,
      // While the base model is on its way, nothing has begun that could pause.
      can_pause: run.loading === null,
      stopping: this.stillStopping(id, run.state),
      screen_path: `/training/runs/${run.id}`,
    };
  }

  private ofSearch(search: Search): Job {
    const id = `${SEARCH}${search.id}`;
    return {
      id,
      title: `Look for good settings: ${search.name}`,
      state: search.state,
      done: String(search.trials),
      total: String(search.most_trials),
      seconds: search.used_seconds,
      seconds_left: null,
      code: search.code,
      reason: search.reason,
      next_step: search.next_step,
      can_pause: true,
      stopping: this.stillStopping(id, search.state),
      screen_path: `/training/searches/${search.id}`,
    };
  }

  private stillStopping(id: string, state: Job['state']): Job['stopping'] {
    if (state !== 'running') this.stopping.delete(id);
    return this.stopping.get(id) ?? null;
  }

  private async get<T>(path: string): Promise<T | null> {
    const { status, value } = await this.ask('GET', path);
    return status < 300 ? (value as T) : null;
  }
}

const text = (number: number | null | undefined): string | null =>
  number == null ? null : String(number);

const isNews = (job: Job): boolean => !isActive(job) || waitsForAnAnswer(job);

function between(start: string | null, end: string | null): number {
  return start && end ? Math.max(0, (Date.parse(end) - Date.parse(start)) / 1000) : 0;
}
