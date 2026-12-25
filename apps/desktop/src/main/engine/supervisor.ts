/**
 * Starts the engine, watches it, starts it again when it stops, and ends it cleanly.
 */
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import http from 'node:http';
import path from 'node:path';

import type { EngineState, Problem } from '../../preload/contract';
import type { EngineCommand } from './command';
import type { EngineAddress, EngineLink } from './link';
import {
  exitProblem,
  namesRefusedLibrary,
  silentProblem,
  spawnProblem,
  type StartProblem,
} from './problems';
import {
  helloLine,
  type InterruptedJobs,
  lineReader,
  parseEngineLine,
  PROTOCOL,
  shutdownLine,
} from './protocol';

export const HEALTH_PATH = '/api/v1/core/health';

export interface Timing {
  /** Wait before each new start. The last one repeats. */
  delays: readonly number[];
  /** After this many failed starts in a row, the app stops trying and says so. */
  maxFailures: number;
  /** An engine that ran this long counts as started, so later stops begin at zero again. */
  stableAfter: number;
  /** Longest silence during a start. The engine reports progress, so a slow disk is fine. */
  startSilence: number;
  healthEvery: number;
  healthTimeout: number;
  /** This many missed health checks in a row mean that the engine hangs. */
  healthMisses: number;
  /** How long the engine may take to finish its writes when the app quits. */
  stopWithin: number;
}

export const DEFAULT_TIMING: Timing = {
  delays: [500, 2000, 5000],
  maxFailures: 3,
  stableAfter: 60_000,
  startSilence: 180_000,
  healthEvery: 10_000,
  healthTimeout: 10_000,
  healthMisses: 3,
  stopWithin: 30_000,
};

export interface SupervisorOptions {
  /** Runs once before the first start. The engine is not started when it finds a problem. */
  prepare?(progress: (step: string) => void): Promise<StartProblem | null>;
  /** Called for each start. Throws a `StartFailure` when a start makes no sense. */
  command(): EngineCommand;
  timing?: Partial<Timing>;
  /** For the first start of the app. When the app starts a crashed engine again, its jobs go on. */
  interruptedJobs?(): InterruptedJobs;
  /** A line of the engine's standard error. */
  onLog(line: string): void;
  /** Looks for the cause of a failed start, for example a file that a virus scanner took away. */
  diagnose?(): Promise<StartProblem | null>;
  /** What happened, for the app's own log. It never holds the token. */
  onNote(note: string): void;
}

/** A reason not to start at all, for example files of two versions. */
export class StartFailure extends Error {
  constructor(readonly problem: StartProblem) {
    super(problem.detail);
  }
}

interface Run {
  child: ChildProcess;
  token: string;
  address: EngineAddress | null;
  /** The system refused to load a library of the engine. */
  refused: boolean;
  /** The engine said itself why it cannot start. */
  reported: Problem | null;
  exited: Promise<void>;
}

export class EngineSupervisor implements EngineLink {
  private readonly timing: Timing;
  private readonly listeners = new Set<(state: EngineState) => void>();
  private current: EngineState = { status: 'stopped', attempt: 0 };
  private run: Run | null = null;
  private failures = 0;
  private stopping = false;
  private wasReady = false;
  private preparation: 'open' | 'running' | 'done' = 'open';
  private restartTimer: NodeJS.Timeout | null = null;
  private stableTimer: NodeJS.Timeout | null = null;
  private silenceTimer: NodeJS.Timeout | null = null;
  private healthTimer: NodeJS.Timeout | null = null;

  constructor(private readonly options: SupervisorOptions) {
    this.timing = { ...DEFAULT_TIMING, ...options.timing };
  }

  address(): EngineAddress | null {
    return this.current.status === 'ready' ? (this.run?.address ?? null) : null;
  }

  state(): EngineState {
    return this.current;
  }

  onState(listener: (state: EngineState) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** The process id, for the diagnostics file and for tests. */
  pid(): number | null {
    return this.run?.child.pid ?? null;
  }

  start(): void {
    if (this.run || this.stopping || this.preparation === 'running') return;
    this.setState({
      status: this.failures === 0 ? 'starting' : 'restarting',
      attempt: this.failures,
    });
    if (this.preparation === 'open' && this.options.prepare) void this.prepareAndLaunch();
    else this.launch();
  }

  private async prepareAndLaunch(): Promise<void> {
    this.preparation = 'running';
    const problem = await this.options
      .prepare?.((step) => this.setState({ ...this.current, progress: { step } }))
      // A check that cannot run must not keep the engine from starting.
      .catch(() => null);
    this.preparation = problem ? 'open' : 'done';
    if (this.stopping) return;
    if (problem) this.fail(problem);
    else this.launch();
  }

  /** The user chose "Try again". */
  retry(): void {
    if (this.current.status !== 'failed' && this.current.status !== 'restarting') return;
    this.clearTimers();
    this.failures = 0;
    this.start();
  }

  /** Asks the engine to finish its writes and waits for it. It is stopped by force only after `stopWithin`. */
  async stop(): Promise<void> {
    this.stopping = true;
    this.clearTimers();
    const run = this.run;
    if (run) {
      this.setState({ status: 'stopping', attempt: 0 });
      run.child.stdin?.write(shutdownLine);
      run.child.stdin?.end();
      const force = setTimeout(() => {
        this.options.onNote('The engine did not stop in time and was stopped by force.');
        killTree(run.child);
      }, this.timing.stopWithin);
      await run.exited;
      clearTimeout(force);
    }
    this.setState({ status: 'stopped', attempt: 0 });
  }

  /** The last way out when the app itself has no time left. */
  killNow(): void {
    this.stopping = true;
    if (this.run) killTree(this.run.child);
  }

  private launch(): void {
    let command: EngineCommand;
    try {
      command = this.options.command();
    } catch (error) {
      if (!(error instanceof StartFailure)) throw error;
      this.fail(error.problem);
      return;
    }

    // 256 random bits, new for each start. It goes through standard input only, because
    // any user of the computer can read command lines, and children inherit variables.
    const token = randomBytes(32).toString('base64url');
    const child = spawn(command.file, command.args, {
      cwd: command.cwd,
      env: command.env,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      // Its own process group, so that `killTree` reaches everything it started.
      detached: process.platform !== 'win32',
    });
    let finished: () => void = () => {};
    const run: Run = {
      child,
      token,
      address: null,
      refused: false,
      reported: null,
      exited: new Promise((resolve) => {
        finished = resolve;
      }),
    };
    this.run = run;

    // A program that could not start gives `error` and no `exit`.
    child.once('error', (error: NodeJS.ErrnoException) => {
      if (child.pid !== undefined) return;
      finished();
      this.options.onNote(`The engine could not be run (${error.code ?? error.name}).`);
      // Not final: a virus scanner can hold a new file for a moment.
      this.ended(run, spawnProblem(error, command.file, process.platform), false);
    });
    child.once('exit', (code, signal) => {
      // Workers of an engine that crashed would go on without anybody watching them.
      killTree(child);
      finished();
      this.options.onNote(`The engine stopped (code ${code ?? '-'}, signal ${signal ?? '-'}).`);
      const problem = run.refused
        ? spawnProblem(
            Object.assign(new Error(), { code: 'EACCES' }),
            path.dirname(command.file),
            process.platform,
          )
        : exitProblem(code, signal);
      this.ended(run, run.reported ?? problem, run.reported !== null);
    });
    child.stdin?.on('error', () => {});
    const interrupted = this.wasReady ? 'go_on' : this.options.interruptedJobs?.();
    child.stdin?.write(helloLine(token, interrupted));
    child.stdout?.on(
      'data',
      lineReader((line) => this.receive(run, line)),
    );
    child.stderr?.on(
      'data',
      lineReader((line) => {
        run.refused ||= namesRefusedLibrary(line);
        this.options.onLog(line);
      }),
    );
    this.watchSilence(run);
  }

  private receive(run: Run, line: string): void {
    if (run !== this.run) return;
    const message = parseEngineLine(line);
    if (!message) {
      this.options.onLog(line);
      return;
    }
    this.watchSilence(run);
    if (message.event === 'failed') {
      run.reported = message.problem;
      return;
    }
    if (message.event === 'progress') {
      if (this.current.status !== 'starting' && this.current.status !== 'restarting') return;
      const { step, done, total } = message;
      this.setState({
        ...this.current,
        progress: {
          step,
          ...(done === undefined ? {} : { done }),
          ...(total === undefined ? {} : { total }),
        },
      });
      return;
    }
    if (message.protocol !== PROTOCOL) {
      run.reported = {
        status: 500,
        code: 'engine_protocol_mismatch',
        detail: 'The app and its engine come from different versions.',
        next_step: 'Install the app again. Your workspaces stay.',
      };
      killTree(run.child);
      return;
    }
    run.address = { port: message.port, token: run.token };
    void this.becomeReady(run);
  }

  private async becomeReady(run: Run): Promise<void> {
    const healthy = await this.checkHealth(run);
    if (run !== this.run || this.stopping) return;
    if (!healthy) {
      killTree(run.child);
      return;
    }
    if (this.silenceTimer) clearTimeout(this.silenceTimer);
    this.silenceTimer = null;
    this.options.onNote(`The engine is ready (process ${run.child.pid ?? '-'}).`);
    this.wasReady = true;
    this.setState({ status: 'ready', attempt: 0 });
    this.stableTimer = setTimeout(() => {
      this.failures = 0;
    }, this.timing.stableAfter);
    this.watchHealth(run, 0);
  }

  private watchHealth(run: Run, misses: number): void {
    this.healthTimer = setTimeout(async () => {
      const healthy = await this.checkHealth(run);
      if (run !== this.run || this.stopping) return;
      const missed = healthy ? 0 : misses + 1;
      if (missed >= this.timing.healthMisses) {
        this.options.onNote('The engine does not answer any more, so it is started again.');
        killTree(run.child);
        return;
      }
      this.watchHealth(run, missed);
    }, this.timing.healthEvery);
  }

  private checkHealth(run: Run): Promise<boolean> {
    const address = run.address;
    if (!address) return Promise.resolve(false);
    return new Promise((resolve) => {
      const request = http.get(
        {
          // Without the shared agent, so that no proxy setting applies.
          agent: false,
          host: '127.0.0.1',
          port: address.port,
          path: HEALTH_PATH,
          headers: { authorization: `Bearer ${address.token}` },
          timeout: this.timing.healthTimeout,
        },
        (response) => {
          response.resume();
          resolve(response.statusCode === 200);
        },
      );
      request.on('timeout', () => request.destroy());
      request.on('error', () => resolve(false));
    });
  }

  private watchSilence(run: Run): void {
    if (this.silenceTimer) clearTimeout(this.silenceTimer);
    this.silenceTimer = null;
    if (run.address) return;
    this.silenceTimer = setTimeout(() => {
      run.reported ??= silentProblem;
      killTree(run.child);
    }, this.timing.startSilence);
  }

  /** `final` means that another try would end the same way. */
  private ended(run: Run, problem: StartProblem, final: boolean): void {
    if (run !== this.run) return;
    this.run = null;
    this.clearTimers();
    if (this.stopping) return;
    this.failures += 1;
    if (final) {
      this.fail(problem);
      return;
    }
    if (this.failures >= this.timing.maxFailures) {
      void this.failWithCause(problem);
      return;
    }
    this.setState({ status: 'restarting', attempt: this.failures });
    const delay = this.timing.delays[Math.min(this.failures - 1, this.timing.delays.length - 1)];
    this.restartTimer = setTimeout(() => this.launch(), delay);
  }

  private async failWithCause(problem: StartProblem): Promise<void> {
    const cause = await this.options.diagnose?.().catch(() => null);
    // The user may have quit in the meantime.
    if (!this.stopping && !this.run) this.fail(cause ?? problem);
  }

  private fail(problem: StartProblem): void {
    this.options.onNote(`The engine was not started again: ${problem.code}.`);
    this.setState({ status: 'failed', attempt: this.failures, problem });
  }

  private clearTimers(): void {
    for (const timer of [
      this.restartTimer,
      this.stableTimer,
      this.silenceTimer,
      this.healthTimer,
    ]) {
      if (timer) clearTimeout(timer);
    }
    this.restartTimer = this.stableTimer = this.silenceTimer = this.healthTimer = null;
  }

  private setState(state: EngineState): void {
    this.current = state;
    for (const listener of [...this.listeners]) listener(state);
  }
}

/** Ends a process and everything it started. */
export function killTree(child: ChildProcess): void {
  const { pid } = child;
  if (pid === undefined) return;
  if (process.platform === 'win32') {
    if (child.exitCode === null) {
      spawnSync('taskkill', ['/pid', String(pid), '/T', '/F'], {
        windowsHide: true,
        stdio: 'ignore',
      });
    }
    return;
  }
  try {
    process.kill(-pid, 'SIGKILL');
  } catch {
    // Nothing is left in the group.
  }
}
