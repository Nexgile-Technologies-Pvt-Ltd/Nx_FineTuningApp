/** What happens to jobs when the window closes, the user quits, or the computer shuts down. */
import type { EndedRun } from '../../preload/contract';
import { APP_NAME } from '../folders';
import { isWorking, type Job, type JobAction } from './job';
import { TrainingWork } from './training';
import { count, installQuestion, names, news, quitQuestion, type Question } from './words';

/** Saving a large checkpoint to a slow disk takes this long at most (proposed). */
const PAUSE_WITHIN = 180_000;
/** Linux waits 5 seconds before it shuts down, Windows and macOS a little longer. */
const SHUTDOWN_WITHIN = 4000;
/** An engine that hangs must not keep an app without a window. */
const LOOK_WITHIN = 3000;

export interface BackgroundParts {
  jobs: {
    active(): readonly Job[];
    look(): Promise<void>;
    follow(ids: readonly string[]): Promise<void>;
    act(id: string, action: JobAction): Promise<boolean>;
    untilStill(ids: readonly string[], within: number): Promise<boolean>;
  };
  hasTray(): boolean;
  /** Shows the icon or the small window, or takes both away. */
  showBehind(jobs: readonly Job[] | null): void;
  /** Whether the big window is open. */
  hasWindow(): boolean;
  /** Whether the user looks at the big window now. */
  isWatched(): boolean;
  closeWindow(): void;
  /** Returns the number of the button. */
  ask(question: Question): Promise<number>;
  /** Shows that the app waits for its jobs, until the returned function is called. */
  showWaiting(text: string): () => void;
  notify(title: string, body: string, job?: Job): void;
  settings: {
    get(name: 'goOn'): readonly string[];
    get(name: 'awaySince'): string;
    set(name: 'goOn', value: readonly string[]): void;
    set(name: 'awaySince', value: string): void;
  };
}

export class Background {
  /** The app runs without its window. */
  private behind = false;
  private asking = false;
  private endsNow = false;
  private told = false;
  private ended: EndedRun[] = [];

  constructor(private readonly parts: BackgroundParts) {}

  /** The big window was closed. Returns false when there is no work, so that the app can quit. */
  async windowClosed(): Promise<boolean> {
    // The last look may be some seconds old, and a training run may have begun since then.
    await Promise.race([
      this.parts.jobs.look(),
      new Promise((resolve) => setTimeout(resolve, LOOK_WITHIN)),
    ]);
    if (this.parts.hasWindow()) return true;
    if (!this.working().length) return false;
    this.stayBehind();
    return true;
  }

  /** The app was started without a window. */
  startBehind(): void {
    this.stayBehind();
  }

  windowOpened(): void {
    this.behind = false;
    this.parts.showBehind(null);
  }

  jobsChanged(jobs: readonly Job[]): void {
    if (this.behind) this.parts.showBehind(jobs);
  }

  /** The training runs that ended while no window was open. The engine tells about its own jobs itself. */
  get endedRuns(): readonly EndedRun[] {
    return this.ended;
  }

  /** The user knows what happened while no window was open. */
  seen(): void {
    this.ended = [];
    this.parts.settings.set('awaySince', '');
  }

  jobNews(job: Job): void {
    if (this.behind && TrainingWork.owns(job.id)) this.keep(job);
    // On the screen, the list of jobs in the top bar says it.
    if (this.parts.isWatched()) return;
    const text = news(job);
    if (text) this.parts.notify(text.title, text.body, job);
  }

  /**
   * The user wants the app to quit, or to install this version, which quits it as well.
   * Returns whether it may.
   */
  async mayQuit(newVersion?: string): Promise<boolean> {
    if (this.endsNow) return true;
    if (this.asking) return false;
    this.asking = true;
    try {
      await this.parts.jobs.look();
      const working = this.working();
      if (working.length === 0) return true;
      const answer = await this.parts.ask(
        newVersion
          ? installQuestion(working, newVersion)
          : quitQuestion(working, this.parts.hasTray()),
      );
      if (this.endsNow) return true;
      if (answer === 1) return await this.pauseAll();
      if (answer === 2) {
        await this.stopAll();
        return true;
      }
      if (!newVersion && this.parts.hasWindow()) this.parts.closeWindow();
      return false;
    } finally {
      this.asking = false;
    }
  }

  /** The user logs out, or the computer shuts down. Nobody can answer a question now. */
  async endNow(): Promise<void> {
    if (this.endsNow) return;
    this.endsNow = true;
    await this.pause(SHUTDOWN_WITHIN);
  }

  /** Jobs that the app paused when it quit go on. */
  async goOn(): Promise<void> {
    const paused = this.parts.settings.get('goOn');
    if (paused.length === 0) return;
    await this.parts.jobs.follow(paused);
    for (const job of this.parts.jobs.active())
      if (paused.includes(job.id) && job.state === 'paused') {
        await this.parts.jobs.act(job.id, 'resume');
      }
    this.parts.settings.set('goOn', []);
  }

  private working(): readonly Job[] {
    return this.parts.jobs.active().filter(isWorking);
  }

  private keep({ id, title, state, reason, next_step, screen_path }: Job): void {
    if (state !== 'succeeded' && state !== 'failed') return;
    const finished_at = new Date().toISOString();
    this.ended = this.ended.filter((run) => run.id !== id);
    this.ended.push({ id, title, state, reason, next_step, screen_path, finished_at });
  }

  private stayBehind(): void {
    this.behind = true;
    if (!this.parts.settings.get('awaySince')) {
      this.parts.settings.set('awaySince', new Date().toISOString());
    }
    this.parts.showBehind(this.parts.jobs.active());
    // The small window says it itself.
    if (this.told || !this.parts.hasTray()) return;
    this.told = true;
    const working = this.working();
    this.parts.notify(
      `${APP_NAME} keeps working`,
      `${count(working.length, 'job')} without a window. Click the icon beside the clock to come back.`,
    );
  }

  private async pauseAll(): Promise<boolean> {
    const done = this.parts.showWaiting('Saving the work, then the app quits');
    try {
      const still = await this.pause(PAUSE_WITHIN);
      if (still.length === 0) return true;
      this.parts.notify(
        `${APP_NAME} is still open`,
        `This did not pause in time: ${names(still)}. Quit again to try once more.`,
      );
      return false;
    } finally {
      done();
    }
  }

  /** Pauses what can go on later. Returns what did not pause in time. The rest ends with the engine. */
  private async pause(within: number): Promise<readonly Job[]> {
    const { jobs, settings } = this.parts;
    const paused = this.working().filter((job) => job.can_pause);
    const ids = paused.map((job) => job.id);
    // Written first: whatever happens in the next seconds, the jobs go on at the next start.
    settings.set('goOn', [...new Set([...settings.get('goOn'), ...ids])]);
    const still = (async () => {
      await this.actOn(paused, 'pause');
      return jobs.untilStill(ids, within);
    })();
    const inTime = await Promise.race([
      still,
      new Promise<false>((resolve) => setTimeout(() => resolve(false), within)),
    ]);
    if (inTime) return [];
    const running = new Set(
      jobs
        .active()
        .filter((job) => job.state === 'running')
        .map((job) => job.id),
    );
    return paused.filter((job) => running.has(job.id));
  }

  private async stopAll(): Promise<void> {
    const working = this.working();
    await this.actOn(working, 'cancel');
    await this.parts.jobs.untilStill(
      working.map((job) => job.id),
      15_000,
    );
  }

  /** Those that wait come first. Otherwise the next one starts as soon as the one before it has stopped. */
  private async actOn(jobs: readonly Job[], action: JobAction): Promise<void> {
    for (const state of ['queued', 'running'])
      await Promise.all(
        jobs.filter((job) => job.state === state).map((job) => this.parts.jobs.act(job.id, action)),
      );
  }
}
