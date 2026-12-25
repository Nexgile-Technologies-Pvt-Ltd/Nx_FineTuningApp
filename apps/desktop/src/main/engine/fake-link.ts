/** For tests: starts the made-up engine and gives access to it. */
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import type { EngineState } from '../../preload/contract';
import { EngineSupervisor, type SupervisorOptions, type Timing } from './supervisor';

const program = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  'e2e',
  'fake-engine.mjs',
);

export interface FakeEngine {
  engine: EngineSupervisor;
  dataFolder: string;
  states: EngineState[];
  notes: string[];
  /** Resolves when the engine has this status, or has it already. */
  reached(status: EngineState['status'], from?: number): Promise<EngineState>;
}

export function fakeEngine(
  behaviour = 'normal',
  timing: Partial<Timing> = {},
  options: Partial<SupervisorOptions> = {},
): FakeEngine {
  const dataFolder = mkdtempSync(path.join(tmpdir(), 'nx engine '));
  const states: EngineState[] = [];
  const notes: string[] = [];
  const engine = new EngineSupervisor({
    command: () => ({
      file: process.execPath,
      args: [program, `--behaviour=${behaviour}`, '--data-dir', dataFolder],
      cwd: dataFolder,
      env: { PATH: process.env['PATH'] ?? '', SystemRoot: process.env['SystemRoot'] ?? '' },
    }),
    timing: {
      delays: [20, 40],
      stableAfter: 60_000,
      healthEvery: 60_000,
      stopWithin: 5000,
      ...timing,
    },
    onLog: () => {},
    onNote: (note) => notes.push(note),
    ...options,
  });
  engine.onState((state) => states.push(state));
  return {
    engine,
    dataFolder,
    states,
    notes,
    reached: (status, from = 0) =>
      new Promise((resolve) => {
        const known = states.slice(from).find((state) => state.status === status);
        if (known) return resolve(known);
        const stop = engine.onState((state) => {
          if (state.status !== status) return;
          stop();
          resolve(state);
        });
      }),
  };
}
