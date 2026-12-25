/** Keeps the computer awake while a job works, and pauses the jobs before the battery is empty. */
import type { KeepAwake } from '../../preload/contract';
import { isWorking, type Job, type JobAction, waitsForAnAnswer } from './watcher';

/** Below this share of the battery, jobs pause (proposed). Systems warn at 10 to 20 percent. */
export const LOW = 0.15;
const LOOK_EVERY = 30_000;

export interface Supply {
  onBattery: boolean;
  /** From 0 to 1. */
  level: number | null;
}

export interface PowerParts {
  keepAwake(): KeepAwake;
  /** The level is null when the computer does not say how full the battery is. */
  supply(): Promise<Supply>;
  /** Stops the computer from sleeping until the returned function is called. */
  stayAwake(): () => void;
  jobs(): readonly Job[];
  act(id: string, action: JobAction): Promise<boolean>;
  /** The jobs were paused because the battery is low. */
  onLow(paused: readonly Job[]): void;
  onPluggedIn(resumed: readonly Job[]): void;
}

export class PowerGuard {
  private release: (() => void) | null = null;
  private timer: NodeJS.Timeout | null = null;
  private busy = false;
  /** Jobs that this class paused. Null as long as the battery was not low since it was charged. */
  private paused: Set<string> | null = null;

  constructor(private readonly parts: PowerParts) {}

  start(): void {
    this.timer = setInterval(() => void this.look(), LOOK_EVERY);
  }

  close(): void {
    if (this.timer) clearInterval(this.timer);
    this.release?.();
    this.release = null;
  }

  get isAwake(): boolean {
    return this.release !== null;
  }

  /** Call it when a job, a setting or the power supply changed. */
  async look(): Promise<void> {
    // One at a time, because pausing a job changes the jobs, which calls this again.
    if (this.busy) return;
    this.busy = true;
    try {
      const supply = await this.parts.supply();
      this.stayAwakeOrNot(supply);
      if (supply.onBattery) await this.pauseWhenLow(supply);
      else await this.goOn();
    } finally {
      this.busy = false;
    }
  }

  private stayAwakeOrNot({ onBattery }: Supply): void {
    const setting = this.parts.keepAwake();
    const wanted =
      this.parts.jobs().some(isWorking) &&
      (setting === 'always' || (setting === 'plugged_in' && !onBattery));
    if (wanted) this.release ??= this.parts.stayAwake();
    else {
      this.release?.();
      this.release = null;
    }
  }

  private async pauseWhenLow({ level }: Supply): Promise<void> {
    // Only once until it is charged. Who lets a job go on after that has decided so.
    if (this.paused || level === null || level > LOW) return;
    const working = this.parts.jobs().filter((job) => isWorking(job) && job.can_pause);
    if (working.length === 0) return;
    const paused: Job[] = [];
    for (const job of working) if (await this.parts.act(job.id, 'pause')) paused.push(job);
    this.paused = new Set(paused.map((job) => job.id));
    if (paused.length > 0) this.parts.onLow(paused);
  }

  private async goOn(): Promise<void> {
    const paused = this.paused;
    if (!paused) return;
    this.paused = null;
    const resumed: Job[] = [];
    for (const job of this.parts.jobs()) {
      const stillPaused =
        job.stopping === 'pause' || (job.state === 'paused' && !waitsForAnAnswer(job));
      if (paused.has(job.id) && stillPaused && (await this.parts.act(job.id, 'resume')))
        resumed.push(job);
    }
    if (resumed.length > 0) this.parts.onPluggedIn(resumed);
  }
}
