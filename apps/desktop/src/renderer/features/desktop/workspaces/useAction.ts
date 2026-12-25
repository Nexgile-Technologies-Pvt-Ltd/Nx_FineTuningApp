import { type Problem, toProblem } from '@nexgile/ui';
import { useState } from 'react';

export interface Action {
  /** The name of what is running now. */
  busy: string | null;
  problem: Problem | null;
  /** Calls `onDone` afterwards, but not when `work` answers false because the user cancelled. */
  run: (name: string, work: () => Promise<unknown>) => Promise<void>;
}

/** Runs one thing at a time, and keeps what went wrong for the screen. */
export function useAction(onDone?: () => void): Action {
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  async function run(name: string, work: () => Promise<unknown>) {
    if (busy !== null) return;
    setBusy(name);
    setProblem(null);
    try {
      if ((await work()) !== false) onDone?.();
    } catch (error) {
      setProblem(toProblem(error));
    } finally {
      setBusy(null);
    }
  }
  return { busy, problem, run };
}
